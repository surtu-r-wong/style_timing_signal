"""Frozen five-session long overrides and breadth diagnostics across four industry panels."""
import argparse
from contextlib import closing
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.data import _connect
from backtest.industry_bear_reversals import flip_mask, market_features
from backtest.industry_cycle import futures_market, market_forward
from backtest.industry_relief_path import AMOUNT, DAILY, PRICES, QUOTES
from backtest.industry_switch import (BASE, INDEX, INDUSTRIES, ROOT, RUNS, confirmed_regime,
                                      industry_signal, select)
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff
from backtest.run_manifest import artifact_record, write_manifest
from signals.common.config import load_db_config

PLAN = ROOT / "docs/plans/2026-12-13-industry-five-day.md"
FAMILIES = {"CITIC_L1": "中信一级", "SW_L1": "申万一级", "SW_L2": "申万二级", "SW_L3": "申万三级"}
HISTORY = RUNS / "20261209-industry-hierarchy-backtest/daily"
PRIOR = RUNS / "20261213-industry-relief-r1/outputs"
BASELINE = "现役"
CITIC = "中信一级"
ALL, RELIEF, PRICE, SWITCH = "翻多五日", "缓和五日", "纯价格五日", "整段切换"
RULES = {ALL: "flip", RELIEF: "relief", PRICE: "price"}
END_EARLY = "2015-04-15"
SPOT = ["000905.SH", "000852.SH"]
REFERENCES = [AMOUNT, DAILY, PRICES, QUOTES, BASE / "closes.csv.gz", PRIOR / "events.csv",
              PRIOR / "windows.csv", PRIOR / "paths.parquet"]


def fixed_five(ew, triggers):
    """Never extend or truncate an active intervention. No cooldown after T+4."""
    if not ew.index.equals(triggers.index) or triggers.isna().any() or not ew.isin([-1, 0, 1]).all():
        raise ValueError("missing or misaligned decisions")
    active = np.zeros(len(ew), dtype=bool)
    entries = np.zeros_like(active)
    for i in np.flatnonzero(triggers):
        if not active[i]:
            entries[i] = True
            active[i:i+5] = True
    return ew.mask(active, 1.), pd.Series(entries, index=ew.index)


def interval_clusters(positions, width=5):
    """Group overlapping return windows; adjacent but disjoint windows stay separate."""
    pos = np.asarray(positions)
    if np.any(np.diff(pos) < 0):
        raise ValueError("unordered event dates")
    return (np.diff(pos, prepend=-width) >= width).cumsum()


def breadth_stats(contrib):
    """Rows are days, columns are sectors ever held with nonzero net weight."""
    totals = contrib.sum(axis=0)
    positive = totals[totals > 0]
    fraction = len(positive) / len(totals) if len(totals) else np.nan
    largest = positive.max() / positive.sum() if len(positive) else np.nan
    return dict(active=len(totals), positive=len(positive), fraction=fraction,
                majority=fraction > .5 if np.isfinite(fraction) else None, largest=largest)


def contribution(panel, rosters, legs, day):
    block = panel.loc[:day].tail(4)
    rows = []
    for t, r in block.iterrows():
        roster = rosters[t.to_period("M")]
        if not roster["ranked_on"] < roster["first_return"] <= t:
            raise ValueError("ranking not available at decision time")
        a, b = set(roster["top"].split("|")), set(roster["stable"].split("|"))
        w = pd.Series({k: (int(k in a) - int(k in b)) / 8 for k in sorted(a ^ b)}, dtype=float)
        if r.reindex(w.index).isna().any():
            raise ValueError("missing held sector")
        rows.append((r.reindex(w.index) - r.mean()) * w)
    table = pd.DataFrame(rows, index=block.index).fillna(0.)
    spread = legs.loc[table.index, "top"] - legs.loc[table.index, "stable"]
    np.testing.assert_allclose(table.sum(axis=1), spread, rtol=0, atol=1e-13)
    return breadth_stats(table)


def read_family(code, context):
    chunks, inputs, sources = [], [], []
    for file in sorted(INDUSTRIES.glob(code + "-*.parquet")):
        panel = pd.read_parquet(file)
        legs, rosters = industry_signal(panel)
        chunks.append(legs.industry)
        inputs.append((panel, rosters, legs))
        sources.append(file)
    saved_path = HISTORY / f"futures-{code}.parquet"
    saved = pd.read_parquet(saved_path)["side"]
    signal = pd.concat(chunks).reindex(saved.index)
    np.testing.assert_allclose(signal, saved["252_8_stable"], rtol=0, atol=0, equal_nan=True)
    np.testing.assert_array_equal(saved.incumbent.loc[context.index], context.ew)
    flags = flip_mask(signal).reindex(context.index) & context.bull.eq(0)
    features = {}
    for panel, rosters, legs in inputs:
        for t in panel.index.intersection(flags.index[flags]):
            features[t] = contribution(panel, rosters, legs, t)
    if len(features) != flags.sum():
        raise ValueError("incomplete flip windows")
    return signal, flags, features, sources + [saved_path]


def context_frame():
    d = pd.read_parquet(DAILY)
    prices = pd.read_parquet(PRICES)
    price_only = market_features(prices[INDEX], pd.Series(1., index=prices.index)).relief
    d["price"] = price_only.loc[d.index].astype(bool)
    d["relief"] = d.relief.astype(bool)
    blend = prices[SPOT].pct_change(fill_method=None).mean(axis=1, skipna=False)
    d["spot10"] = market_forward(blend, 10)
    d["after5"] = (1 + d.spot10) / (1 + d.spot5) - 1
    prev = pd.read_parquet(PRIOR / "paths.parquet")
    for k in ["price", "relief"]:
        np.testing.assert_array_equal(d.loc[prev.index, k], prev["price_only" if k == "price" else k])
    return d


def make_accounts(d):
    signals, flags, entries = {}, {}, {}
    targets = pd.DataFrame({BASELINE: d.ew})
    events, coverage, sources = [], [], []
    for code, name in FAMILIES.items():
        original, flip, features, refs = read_family(code, d)
        sources.extend(refs)
        signal = original.reindex(d.index)
        signals[name] = signal
        eligible = d.bull.eq(0) & signal.notna()
        coverage.append(dict(family=name, first=original.first_valid_index(), available=signal.count(),
                             bear_days=eligible.sum(), flips=flip.sum(), relief_flips=(flip & d.relief).sum()))
        flags[name] = flip
        targets[name, SWITCH] = select(d.bull, d.ew, signal)
        for rule, tag in RULES.items():
            triggers = flip if tag == "flip" else flip & d[tag]
            targets[name, rule], entries[name, rule] = fixed_five(d.ew, triggers)
        for t, feat in sorted(features.items()):
            i = d.index.get_loc(t)
            future = signal.iloc[i:i+5]
            persistent = bool(future.eq(1).all()) if len(future) == 5 and future.notna().all() else None
            events.append(dict(family=name, date=t, position=i, episode=d.episode_start.at[t],
                               ew=d.ew.at[t], relief=d.relief.at[t], price=d.price.at[t],
                               known=d.known.at[t], spot5=d.spot5.at[t], spot10=d.spot10.at[t],
                               after5=d.after5.at[t], persistent=persistent, **feat))
    np.testing.assert_array_equal(targets[CITIC, SWITCH], d["switch"])
    events = pd.DataFrame(events).sort_values(["date", "family"]).reset_index(drop=True)
    common = pd.DataFrame(signals).notna().all(axis=1) & d.bull.eq(0)
    events["common"] = common.reindex(events.date).to_numpy()
    events["cluster"] = interval_clusters(events.position)
    citic = events.query("family == @CITIC").set_index("date")
    prior = pd.read_csv(PRIOR / "windows.csv", parse_dates=["date"]).query("flip").set_index("date")
    pd.testing.assert_index_equal(citic.index, prior.index)
    np.testing.assert_array_equal(citic.positive, prior.pos_count)
    np.testing.assert_array_equal(citic.active, prior.active)
    for row in coverage:
        row["common_days"] = common.sum()
        row["common_flips"] = (flags[row["family"]] & common).sum()
    return targets, entries, events, pd.DataFrame(coverage), pd.DataFrame(signals), sources


def periods(dates):
    excluded = dates.strftime("%Y-%m").isin(["2024-02", "2026-11"])
    return {"上市以来": dates, "2016年以来": dates[dates >= "2016-01-01"],
            "截至2023年": dates[dates < "2024-01-01"], "2024年以来": dates[dates >= "2024-01-01"],
            "去两个已知月": dates[~excluded]}


def performance(targets, books, entries):
    rows = []
    for key, book in books.items():
        family, rule = ("基准", BASELINE) if key == BASELINE else key
        for label, dates in periods(targets.index).items():
            returns = book.ret.loc[dates]
            base = books[BASELINE].ret.loc[dates]
            changed = targets[key].ne(targets[BASELINE])
            overlap = changed & targets[CITIC, ALL].ne(targets[BASELINE])
            row = dict(family=family, rule=rule, period=label, days=len(dates),
                       different=int(changed.loc[dates].sum()), overlap=int(overlap.loc[dates].sum()),
                       trades=int(entries[key].loc[dates].sum()) if key in entries else None,
                       annual=ann_return(returns), sharpe=sharpe(returns), mdd=max_drawdown(returns),
                       nav=(1 + returns).prod(), cost=ann_return(book.cost_return.loc[dates]),
                       delta=sharpe(returns)-sharpe(base))
            if key != BASELINE and label == "上市以来":
                ci = paired_block_bootstrap_sharpe_diff(returns, base, block=20, n=4000, seed=1213)
                row.update(lo=ci["ci_lo"], hi=ci["ci_hi"])
            rows.append(row)
    return pd.DataFrame(rows)


def reconcile(books, entries, targets):
    """Reconcile full NAV, aggregating back-to-back overrides and including cost drift."""
    rows = []
    dates = targets.index
    baseline = books[BASELINE]
    for key, flag in entries.items():
        starts = np.flatnonzero(flag)
        if not len(starts):
            np.testing.assert_allclose(books[key].ret, baseline.ret, atol=1e-13)
            continue
        blocks = np.split(starts, np.flatnonzero(np.diff(starts) > 5) + 1)
        b = books[key]
        pre = (b.equity + b.cost) / (baseline.equity + baseline.cost)
        end = b.equity.iloc[-1] / baseline.equity.iloc[-1]
        boundaries = [pre.iloc[block[0]+1] if block[0]+1 < len(dates) else end for block in blocks]
        np.testing.assert_allclose(boundaries[0], 1., atol=1e-12, rtol=0)
        ratios = []
        changed = targets[key].ne(targets[BASELINE])
        other = targets[CITIC, ALL].ne(targets[BASELINE])
        for i, block in enumerate(blocks):
            a, z = block[0], block[-1] + 5
            stop = blocks[i+1][0]+1 if i+1 < len(blocks) else len(dates)-1
            ratio = (boundaries[i+1] if i+1 < len(blocks) else end) / boundaries[i]
            ratios.append(ratio)
            rows.append(dict(family=key[0], rule=key[1], date=dates[a], triggers=len(block),
                             restore=dates[z+1] if z+1 < len(dates) else pd.NaT,
                             different=changed.iloc[a:z].sum(), overlap=(changed & other).iloc[a:z].sum(),
                             last=dates[stop], ratio=ratio, relative=ratio-1))
        np.testing.assert_allclose(np.prod(ratios), end, rtol=0, atol=1e-12)
    return pd.DataFrame(rows)


def single_trades(market, d, events, entries):
    """Counterfactual one-off holds; identical pre-event EW positions, actual OI and roll path."""
    dates = d.index
    isolated = {}
    for j, event in events.iterrows():
        s = d.ew.copy()
        s.iloc[event.position:event.position+5] = 1.
        isolated[j] = s
    rows = []
    for start in range(0, len(events), 24):
        batch = pd.DataFrame({BASELINE: d.ew, **dict(list(isolated.items())[start:start+24])})
        ledgers = batch_close_ledgers(market, batch, cost_bps=3.)
        for j in batch.columns[1:]:
            event, book = events.loc[j], ledgers[j]
            t, i = event.date, int(event.position)
            different = int((batch[j] != d.ew).sum())
            row = dict(family=event.family, date=t, relief=event.relief, price=event.price, ew=event.ew,
                       different=different, accepted=entries[event.family, ALL].at[t],
                       accepted_relief=entries[event.family, RELIEF].at[t])
            if i + 6 < len(dates):
                def growth(b):
                    # Divide out the held position's move before entry; include both close trades.
                    before = b.equity.iloc[i+1] + b.cost.iloc[i+1]
                    return b.equity.iloc[i+6] / before
                alt, base = growth(book), growth(ledgers[BASELINE])
                row.update(fill=dates[i+1], restore=dates[i+6], base=base-1, override=alt-1,
                           excess=alt-base, ratio=alt/base)
            rows.append(row)
    return pd.DataFrame(rows)


def event_stats(label, x):
    r = dict(group=label, n=len(x), episodes=x.episode.nunique())
    for key in ["spot5", "spot10", "after5", "excess"]:
        v = x[key].dropna()
        r.update({key + "_n": len(v), key + "_up": int((v > 1e-12).sum()), key + "_mean": v.mean(),
                  key + "_median": v.median()})
    r["stay"] = x.persistent.dropna().astype(float).mean()
    return r


def event_summary(e):
    rows = []
    for family, block in e.groupby("family", sort=False):
        for label, group in [("全部翻多", block), ("缓和", block[block.relief]),
                             ("未缓和", block[~block.relief]), ("共同期缓和", block[block.common & block.relief]),
                             ("缓和且现役空", block[block.relief & block.ew.eq(-1)])]:
            rows.append(event_stats(f"{family} / {label}", group))
    # Compute overlap from all relief events first. An entire connected component
    # is excluded if it contains a CITIC trigger. Within SW take the first date.
    joint = e[e.relief].copy()
    joint['level'] = joint.family.map({v:i for i,v in enumerate(FAMILIES.values())})
    joint = joint.sort_values(['date','level']).drop(columns='level')
    joint["relief_cluster"] = interval_clusters(joint.position)
    joint["with_citic"] = joint.groupby("relief_cluster").family.transform(lambda s: s.eq(CITIC).any())
    sw = joint[~joint.family.eq(CITIC)].drop_duplicates("relief_cluster")
    rows.append(event_stats("申万缓和合并 / 取最早日", sw))
    rows.append(event_stats("申万缓和合并 / 与中信不重叠", sw[~sw.with_citic]))
    return pd.DataFrame(rows), joint


def dispersion_summary(e):
    rows = []
    samples = dict(list(e.groupby("family")))
    samples["中信去两例"] = e[(e.family == CITIC) & ~e.known]
    samples["申万合并取最早日"] = e[e.family != CITIC].sort_values(["date", "family"]).copy()
    sw = samples["申万合并取最早日"]
    # If more than one level triggers on the same first day, prefer L1, then L2.
    sw = sw.assign(level=sw.family.map({v:i for i,v in enumerate(FAMILIES.values())}))
    samples["申万合并取最早日"] = sw.sort_values(["date", "level"]).iloc[
        np.flatnonzero(np.diff(sw.position.to_numpy(), prepend=-5) >= 5)]
    for name, x in samples.items():
        for tag, part in [("过半", x[x.majority.eq(True)]), ("未过半", x[x.majority.eq(False)])]:
            rows.append(event_stats(name + " / " + tag, part))
        for feature in ["fraction", "largest"]:
            r = dict(group=name + " / " + ("正贡献占比" if feature == "fraction" else "最大占比") + "秩相关",
                     n=len(x), episodes=x.episode.nunique())
            for col in ["spot5", "after5", "persistent"]:
                p = x[[feature, col]].dropna().astype(float).rank()
                r["rho_" + col] = p[feature].corr(p[col]) if p.nunique().min() > 1 else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


def early_prices(file, frozen):
    """Freeze an intentionally separate pre-IC diagnostic, not a vintage-certified panel."""
    baseline = pd.read_parquet(INDUSTRIES / "CITIC_L1-2013.parquet")
    codes = [INDEX, *baseline.columns]
    if frozen:
        shutil.copyfile(frozen, file)
    else:
        with closing(_connect(load_db_config())) as conn:
            conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout='30s'")
                cur.execute("""SELECT trade_date,index_code,close::float8,
                    CASE WHEN index_code=%s THEN amount::float8 END
                    FROM stock_selector.index_daily WHERE index_code=ANY(%s)
                    AND trade_date BETWEEN '2009-10-09' AND %s ORDER BY 1,2""", (INDEX, codes, END_EARLY))
                panel = pd.DataFrame(cur.fetchall(), columns=["date","code","close","amount"])
        panel.to_parquet(file, index=False)
    long = pd.read_parquet(file)
    long.date = pd.to_datetime(long.date)
    px = long.pivot(index="date", columns="code", values="close")[codes]
    if px.index[-1] != pd.Timestamp(END_EARLY) or not (px[INDEX] > 0).all():
        raise ValueError("invalid early market calendar")
    amount = long[long.code.eq(INDEX)].set_index("date").amount.reindex(px.index)
    if not (amount > 0).all():
        raise ValueError("invalid early amount")
    for c in baseline.columns:
        if not px.loc[px[c].first_valid_index():, c].gt(0).all():
            raise ValueError(f"invalid early industry prices {c}")
    overlap = baseline.loc[:END_EARLY].iloc[1:]
    ret = px[baseline.columns].pct_change(fill_method=None)
    np.testing.assert_allclose(ret.loc[overlap.index], overlap, rtol=0, atol=1e-10, equal_nan=True)
    anchor = pd.read_csv(AMOUNT, index_col=0, parse_dates=True).loc[:END_EARLY]
    np.testing.assert_allclose(px.loc[anchor.index, INDEX], anchor.close, atol=1e-8, rtol=0)
    np.testing.assert_allclose(amount.loc[anchor.index], anchor.amount, rtol=0, atol=.01)
    return px[INDEX], amount, ret


def early_diagnostic(file, frozen):
    close, amount, returns = early_prices(file, frozen)
    features = market_features(close, amount)
    spot = pd.read_csv(BASE / "closes.csv.gz", index_col=0, parse_dates=True)[SPOT].loc[:END_EARLY]
    blend = spot.pct_change(fill_method=None).mean(axis=1, skipna=False)
    state = confirmed_regime(close)
    d = pd.DataFrame(dict(bull=state, relief=features.relief, close=close, amount=amount))
    for h in (5, 10):
        d[f"index{h}"] = market_forward(close.pct_change(fill_method=None), h)
        d[f"spot{h}"] = market_forward(blend, h)
    # Only the proxy extends the 2013 constituents backwards. Do not mix it with the
    # strictly versioned signals, which keep the previous study's original state seed.
    proxy, _ = industry_signal(returns.loc["2009-12-31":])
    d["proxy"] = proxy.industry
    d["flip"] = flip_mask(d.proxy) & state.eq(0)
    d["original_bull"] = confirmed_regime(close.loc["2014-01-02":])
    coverage = []
    for code, name in FAMILIES.items():
        s = pd.read_parquet(HISTORY / f"futures-{code}.parquet")["side"]["252_8_stable"].reindex(d.index)
        d[code] = s
        eligible = s.notna() & d.original_bull.eq(0)
        coverage.append(dict(family=name, first=s.first_valid_index(), available=s.count(),
                             bear_days=eligible.sum(), flips=(flip_mask(s) & eligible).sum()))
    coverage.append(dict(family="旧名单反推", first=d.proxy.first_valid_index(), available=d.proxy.count(),
                         bear_days=(state.eq(0) & d.proxy.notna()).sum(), flips=d.flip.sum()))
    return d, pd.DataFrame(coverage)


def study(inputs, frozen):
    early, early_coverage = early_diagnostic(inputs / "early.parquet", frozen)
    d = context_frame()
    targets, entries, events, coverage, signals, sources = make_accounts(d)
    market = futures_market(pd.read_csv(QUOTES, parse_dates=["date"]), d.index)
    books = batch_close_ledgers(market, targets, cost_bps=3.)
    for key, column in [(BASELINE,"ew_net"), ((CITIC, SWITCH),"switch_net")]:
        np.testing.assert_allclose(books[key].ret, d[column], rtol=0, atol=1e-12)
    metrics = performance(targets, books, entries)
    trades = single_trades(market, d, events, entries)
    events = events.merge(trades[["family","date","excess"]], on=["family","date"], validate="1:1")
    summary, groups = event_summary(events)
    names = {k: (k if isinstance(k, str) else "_".join(k)) for k in books}
    ledger = pd.DataFrame({names[k]: b.ret for k,b in books.items()})
    positions = targets.copy()
    positions.columns = list(names.values())
    daily = pd.concat({"target": positions, "net": ledger, "industry": signals,
                       "cost": pd.DataFrame({names[k]: b.cost_return for k,b in books.items()})}, axis=1)
    early_events = early[early.flip].rename_axis("date").reset_index()[
        ["date", "relief", "index5", "index10", "spot5", "spot10"]]
    tables = dict(metrics=metrics, trades=trades, reconciliation=reconcile(books, entries, targets),
                  summary=summary, breadth=dispersion_summary(events),
                  events=events, groups=groups, coverage=coverage, early_events=early_events,
                  early_coverage=early_coverage)
    return tables, daily, early, sources



def run(dest, frozen=None):
    from backtest.industry_five_day_report import workbook, plot
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "run"
        inputs, outputs = out / "inputs", out / "outputs"
        inputs.mkdir(parents=True)
        outputs.mkdir()
        shutil.copyfile(PLAN, inputs / "plan.md")
        tables, daily, early, sources = study(inputs, frozen)
        for key, table in tables.items():
            table.to_csv(outputs / f"{key}.csv", index=False)
        daily.to_parquet(outputs / "daily.parquet")
        early.to_parquet(outputs / "early_daily.parquet")
        workbook(outputs / "五日干预与跨行业复核.xlsx", tables)
        plot(outputs / "五日账户与月份敏感性.png", daily, tables)
        scripts = [ROOT / f"backtest/{name}.py" for name in
                   ("industry_five_day", "industry_five_day_report", "industry_bear_reversals",
                    "industry_switch", "industry_hierarchy_cycle", "industry_cycle", "industry_relief_path",
                    "intraday_flow_pilot", "paired_bootstrap", "metrics", "data")]
        scripts.append(ROOT / "signals/equal_weight/generate_signal.py")
        write_manifest(out, {"status": "complete", "scope": "exploratory",
                             "cutoff": str(daily.index[-1].date()), "sessions": len(daily),
                             "early_proxy_only": True, "fee_bps": 3, "bootstrap_seed": 1213,
                             "sources": [artifact_record(p, ROOT) for p in REFERENCES + sources + scripts],
                             "artifacts": [artifact_record(p, out) for p in sorted(out.glob("*/*"))]})
        out.rename(dest)
    print(tables["metrics"].query("period == '上市以来'").round(4).to_string(index=False))
    print(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--early", type=Path, help="use a frozen early.parquet to replay offline")
    args = parser.parse_args()
    run(args.output, args.early)
