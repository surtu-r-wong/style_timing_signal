"""Audit every CITIC bearish-regime long flip from the original fixed account."""
import argparse
from contextlib import closing
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.data import _connect
from backtest.industry_cycle import futures_market, market_forward
from backtest.industry_switch import (BASE, BREADTH, CUTOFF, INDEX, INDUSTRIES, PLAN, ROOT,
                                      RUNS, confirmed_regime, industry_signal, leg_scores, select)
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import sharpe, ann_return, max_drawdown
from backtest.run_manifest import artifact_record, write_manifest
from signals.common.config import load_db_config

KNOWN = pd.to_datetime(["2024-02-02", "2026-11-23"])
SIDES = RUNS / "20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet"
PRIOR = RUNS / "20261211-bull-bear-futures/主指数逐日.parquet"
EDITIONS = [INDUSTRIES / f"CITIC_L1-{v}.parquet" for v in ("2013", "2020")]
SOURCES = [*EDITIONS, SIDES, PRIOR, BASE / "contracts.csv.gz", BREADTH / "index_closes.parquet",
           BREADTH / "stock_breadth.parquet"]


def load_amount(close, dest, frozen):
    if frozen:
        shutil.copyfile(frozen, dest)
    else:
        with closing(_connect(load_db_config())) as conn:
            conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with conn.cursor() as cur:
                cur.execute("""SELECT trade_date,close::float8,amount::float8
                    FROM stock_selector.index_daily WHERE index_code=%s
                    AND trade_date BETWEEN %s AND %s ORDER BY 1""",
                            (INDEX, close.index[0].date(), CUTOFF))
                pd.DataFrame(cur.fetchall(), columns=["date", "close", "amount"]).to_csv(dest, index=False)
    panel = pd.read_csv(dest, index_col=0, parse_dates=True)
    pd.testing.assert_index_equal(panel.index, close.index, check_names=False)
    np.testing.assert_allclose(panel.close, close, rtol=0, atol=1e-8)
    return panel.amount


def market_features(close, amount):
    change = close.pct_change(fill_method=None)
    shock = change.abs() / amount.where(amount > 0)
    q = shock.shift(5).rolling(60).quantile(.90)
    recent = shock.shift(1).rolling(4).max()
    relief = ((recent > q) & (shock <= q)).where(q.notna() & recent.notna() & shock.notna())
    move = close.pct_change(20, fill_method=None)
    return pd.DataFrame({"market20": move, "oversold": move.le(-.1).where(move.notna()),
                         "shock_ratio": shock / q, "prior_peak_ratio": recent / q, "relief": relief})


def participation(returns):
    r = np.log1p(returns).rolling(5).sum()
    common = r.notna() & r.shift(5).notna()
    now = (r.gt(0) & common).sum(axis=1) / common.sum(axis=1)
    past = (r.shift(5).gt(0) & common).sum(axis=1) / common.sum(axis=1)
    return pd.DataFrame({"industry_up_5": now, "previous_up_5": past,
                         "expanding": (now > past).where(now.notna())})


def counterfactuals(panel, legs, rosters, dates):
    """Replay one change at a time. Only history through T can enter each score."""
    rows = []
    for t in dates:
        month = t.to_period("M")
        row = dict(date=t)
        history = legs.loc[:t, ["top", "stable"]]
        # 63 observations suffice for a full 20/40/5 score, plus the return anchor.
        block = history.tail(65).copy()
        row["zero_spread"] = altered_score(block, block.stable.iloc[-1])
        spread = block.top - block.stable
        row["keep_outgoing"] = altered_score(block, block.stable.iloc[-1] + spread.iloc[-21])
        row["prior_roster"] = np.nan
        if month - 1 in rosters:
            current = block.index[block.index.to_period("M") == month]
            for leg in ["top", "stable"]:
                past = rosters[month - 1][leg].split("|")
                block.loc[current, leg] = panel.loc[current, past].mean(axis=1, skipna=False)
                row[leg + "_changes"] = len(set(rosters[month][leg].split("|")) - set(past))
            if block.notna().all().all():
                row["prior_roster"] = leg_scores(block).factor_value.iloc[-1]
        rows.append(row)
    return pd.DataFrame(rows).set_index("date") if rows else pd.DataFrame()


def altered_score(block, last):
    trial = block.copy()
    trial.iloc[-1, 0] = last
    return leg_scores(trial).factor_value.iloc[-1]


def realized_windows(net, cost, h):
    """Charge fill costs at T+1; include T+2..T+h+1 marks, before the last rebalance."""
    # Net and cost are each relative to equity before the close. At a fill the
    # capital before trading is (1 + net + cost) times that prior equity.
    pre = 1 + net + cost
    return (pre.shift(-h - 1) / pre.shift(-1)
            * (1 + net).rolling(h).apply(np.prod, raw=True).shift(-h)) - 1


def disagreement(d, t):
    """Follow the original long vs short until the first target change."""
    start = d.index.get_loc(t)
    if not d.lead.at[t]:
        return {}
    stop = start
    while stop < len(d) and d.lead.iloc[stop]:
        stop += 1
    h = min(stop - start, len(d) - start - 2)
    result = dict(lead_days=max(0, h), lead_closed=stop + 1 < len(d))
    if h > 0:
        end = start + h + 1
        result["last_mark"] = d.index[end]
        for k in ("switch", "ew"):
            net, cost = d[k + "_net"], d[k + "_cost"]
            pre = 1 + net + cost
            result[k + "_lead"] = ((1 + net.iloc[start+1:end]).prod()
                                    * pre.iloc[end] / pre.iloc[start+1] - 1)
        result["lead_gap"] = result["switch_lead"] - result["ew_lead"]
    return result


def flip_mask(side):
    return side.eq(1) & side.shift().eq(-1)


def account_history(d):
    quotes = pd.read_csv(BASE / "contracts.csv.gz", parse_dates=["date"])
    market = futures_market(quotes, d.index)
    targets = d[["switch", "ew"]]
    books = batch_close_ledgers(market, targets, cost_bps=3.)
    prior = pd.read_parquet(PRIOR)
    np.testing.assert_array_equal(d.bull.loc[prior.index], prior["牛熊状态"]["20%反转"])
    for name, label in [("switch", "20%反转 牛用现役·熊用挑战者"), ("ew", "固定现役")]:
        book = books[name]
        np.testing.assert_allclose(book.ret.loc[prior.index], prior["净日收益"][label], rtol=0, atol=1e-12)
        d[name + "_net"] = book.ret
        d[name + "_cost"] = book.cost_return
        for h in [5, 20]:
            d[name + str(h)] = realized_windows(book.ret, book.cost_return, h)
    for h in [5, 20]:
        d["gap" + str(h)] = d["switch" + str(h)] - d["ew" + str(h)]


def build(inputs, frozen):
    prices = pd.read_parquet(BREADTH / "index_closes.parquet")
    close = prices[INDEX]
    amount = load_amount(close, inputs / "amount.csv", frozen)
    d = market_features(close, amount)
    d["bull"] = confirmed_regime(close)
    d["episode"] = d.bull.ne(d.bull.shift()).cumsum().where(d.bull.notna())
    d["episode_start"] = d.index.to_series().groupby(d.episode).transform("min")
    breadth = pd.read_parquet(BREADTH / "stock_breadth.parquet")
    d["stock_up"] = breadth["端点1_上涨"] / breadth["端点1_可比"]
    blend = prices[["000905.SH", "000852.SH"]].pct_change(fill_method=None).mean(axis=1, skipna=False)
    for h in [5, 20]:
        d["spot" + str(h)] = market_forward(blend, h)
    saved = pd.read_parquet(SIDES)["side"].loc["2015-04-16":]
    d = d.loc[saved.index].copy()
    if d.index[-1] != pd.Timestamp(CUTOFF):
        raise ValueError("unexpected historical endpoint")
    d["ew"] = saved.incumbent
    parts, checks = [], []
    for file in EDITIONS:
        panel = pd.read_parquet(file)
        legs, rosters = industry_signal(panel)
        legs["spread"] = legs.top - legs.stable
        legs["wins4"] = legs.spread.gt(0).rolling(4).sum()
        legs["first4"] = legs.wins4.eq(4) & legs.wins4.shift().ne(4)
        legs["out20"] = legs.spread.shift(20)
        legs["out5"] = legs.raw.shift(5)
        legs["yesterday"] = legs.score.shift()
        legs["relative20"] = (1 + legs.spread).rolling(20).apply(np.prod, raw=True) - 1
        legs["mean40"] = legs.relative20.rolling(40).mean()
        parts.append(legs.join(participation(panel)))
        flips = legs.index[flip_mask(legs.industry)].intersection(d.index[d.bull.eq(0)])
        checks.append(counterfactuals(panel, legs, rosters, flips))
    d = d.join(pd.concat(parts)).join(pd.concat(checks))
    np.testing.assert_allclose(d.industry, saved["252_8_stable"], rtol=0, atol=0, equal_nan=True)
    d["switch"] = select(d.bull, d.ew, d.industry)
    d["flip"] = flip_mask(d.industry)
    d["lead"] = d["switch"].eq(1) & d.ew.eq(-1)
    d["known"] = d.index.isin(KNOWN)
    d["fill"] = d.index.to_series().shift(-1)
    d["available"] = np.maximum(0, len(d) - np.arange(len(d)) - 2).clip(max=20)
    d["spot_to_date"] = ((1 + blend).cumprod().iloc[-1] / (1 + blend).cumprod().shift(-1) - 1).where(
        (d.available > 0) & (d.available < 20))
    account_history(d)
    return d

def summaries(d):
    bear = d.bull.eq(0) & d.industry.notna()
    flips = d.flip & bear
    rows = []
    for label, mask in [("熊市翻多", flips), ("剔除已知两次", flips & ~d.known),
                        ("翻多时现役仍空", flips & d.lead), ("现役仍空剔除两次", flips & d.lead & ~d.known),
                        ("翻多时现役非空", flips & ~d.lead), ("牛市翻多", d.flip & d.bull.eq(1)),
                        ("熊市可比日", bear), ("熊市现役空头日", bear & d.ew.eq(-1))]:
        rows.append(group_row(label, d[mask]))
    for col, label in [("oversold", "超跌"), ("relief", "冲击缓和"), ("expanding", "行业扩散")]:
        for scope, mask in [("", flips), ("去两次", flips & ~d.known), ("可比日", bear)]:
            for status in [True, False]:
                part = d[mask & d[col].eq(status)]
                rows.append(group_row(scope + label + ("有" if status else "无"), part))
    return pd.DataFrame(rows)


def group_row(label, part):
    row = dict(group=label, n=len(part), episodes=part.episode.nunique())
    for h in [5, 20]:
        spot = part[f"spot{h}"].dropna()
        gap = part[f"gap{h}"].dropna()
        row.update({f"n{h}": len(spot), f"up{h}": int((spot > 0).sum()), f"mean{h}": spot.mean(),
                    f"median{h}": spot.median(), f"beats{h}": int((gap > 1e-12).sum()),
                    f"avg_gap{h}": gap.mean()})
    return row


def concentration(d):
    months = d.index.to_period("M")
    a, b = KNOWN.to_period("M")
    results = []
    for start in ["2015-04-16", "2016-01-04", "2024-01-02"]:
        for exclude in [[], [a], [b], [a, b]]:
            sub = d[(d.index >= start) & ~months.isin(exclude)]
            for k in ("switch", "ew"):
                r = sub[k + "_net"]
                results.append(dict(start=start, exclude=" ".join(map(str, exclude)) or "无",
                                    account=k, n=len(sub), sharpe=sharpe(r), annual=ann_return(r),
                                    drawdown=max_drawdown(r)))
    return pd.DataFrame(results)


def attribution(d):
    """Factor relative NAV into non-overlapping decision intervals, including costs."""
    legs = pd.DataFrame(index=d.index)
    for k in ["switch", "ew"]:
        legs[k] = realized_windows(d[k + "_net"], d[k + "_cost"], 1)
    legs = legs.iloc[:-2]
    direction = (d["switch"] - d.ew).loc[legs.index]
    rows = []
    for _, block in legs.groupby(direction.ne(direction.shift()).cumsum()):
        t, u = block.index[0], block.index[-1]
        growth = (1 + block).prod()
        rows.append(dict(date=t, last=u, days=len(block), side=direction.at[t],
                         flip=d.flip.at[t], known=d.known.at[t], switch_segment=growth["switch"] - 1,
                         ew_segment=growth.ew - 1, log_gap=np.log(growth["switch"] / growth.ew)))
    records = pd.DataFrame(rows)
    # Compare pre-trade marks on the first fill and final observation.
    log_nav = {}
    for k in ["switch", "ew"]:
        net = d[k + "_net"]
        pre = 1 + net + d[k + "_cost"]
        log_nav[k] = np.log1p(net.iloc[1:-1]).sum() + np.log(pre.iloc[-1] / pre.iloc[1])
    np.testing.assert_allclose(records.log_gap.sum(), log_nav["switch"] - log_nav["ew"], atol=1e-12)
    return records


def tables(d):
    bear = d.bull.eq(0) & d.industry.notna()
    events = d[d.flip & bear].copy()
    events = events.join(pd.DataFrame([disagreement(d, t) for t in events.index], index=events.index))
    # Contiguous groups of overlapping realized intervals, including censored tails.
    starts = d.index.get_indexer(events.index) + 2
    events["cluster"] = (np.diff(starts, prepend=-100) >= 20).cumsum()
    events["outcome"] = np.select([events.spot20.isna(), events.spot20.gt(0)], ["待满20日", "上涨"], "非正")
    events["score_delta"] = (events.raw - events.out5) / 5
    check = events.loc[KNOWN, ["zero_spread", "prior_roster"]]
    np.testing.assert_allclose(check, [[.03385, .1426], [.05952, -.2414]], atol=.00006)
    episodes = []
    for t, block in d[d.bull.eq(0)].groupby("episode_start"):
        mask = block.industry.notna()
        episodes.append(dict(start=t, last=block.index[-1], days=len(block), valid=int(mask.sum()),
                             n_flips=int(block.flip.sum()), lead_flips=int((block.flip & block.lead).sum()),
                             lead_dates=int(block.lead.sum())))
    cols = ["episode_start", "cluster", "ew", "lead", "fill", "available", "outcome",
            "spot5", "spot20", "spot_to_date", "gap5", "gap20", "lead_days", "last_mark",
            "lead_closed", "switch_lead", "ew_lead", "lead_gap", "switch5", "ew5", "switch20", "ew20"]
    mech = ["market20", "oversold", "prior_peak_ratio", "shock_ratio", "relief", "industry_up_5",
            "previous_up_5", "expanding", "stock_up", "top", "stable", "spread", "out20",
            "relative20", "mean40", "raw", "out5", "score_delta", "yesterday", "score", "wins4",
            "zero_spread", "keep_outgoing", "prior_roster", "top_changes", "stable_changes"]
    streaks = d.loc[bear & d.first4.eq(True), ["episode_start", "flip", "ew", "score", "spot5", "spot20"]]
    return {"events": events[cols].rename_axis("date").reset_index(),
            "mechanisms": events[mech].rename_axis("date").reset_index(),
            "groups": summaries(d), "episodes": pd.DataFrame(episodes), "concentration": concentration(d),
            "streaks": streaks.rename_axis("date").reset_index(), "attribution": attribution(d)}


LABELS = {
    "date": "观察日", "episode_start": "熊市确认", "cluster": "重叠组", "ew": "现役方向",
    "lead": "现役仍空", "fill": "成交日", "available": "可评天数", "outcome": "20日方向",
    "spot_to_date": "未满窗口迄今", "lead_days": "分歧天数", "last_mark": "分歧末日",
    "lead_closed": "分歧已走完", "switch_lead": "分歧切换", "ew_lead": "分歧现役", "lead_gap": "分歧收益差",
    "market20": "全指过去20日", "oversold": "超跌", "prior_peak_ratio": "前4日冲击峰值倍数",
    "shock_ratio": "当日冲击倍数", "relief": "冲击缓和", "industry_up_5": "近5日上涨行业占比",
    "previous_up_5": "前5日上涨行业占比", "expanding": "行业扩散", "stock_up": "当日上涨股占比",
    "top": "领涨收益", "stable": "低波收益", "spread": "当日差", "out20": "移出20日差",
    "relative20": "20日复利差", "mean40": "其40日均值", "raw": "当日原始分", "out5": "移出5日原始分",
    "score_delta": "平滑分当日变化", "yesterday": "前日分", "score": "当日分",
    "wins4": "近4日领涨胜出天数", "flip": "当日翻多",
    "side": "切换减现役方向", "known": "已知两次", "switch_segment": "切换区间收益",
    "ew_segment": "现役区间收益", "log_gap": "相对净值对数变化",
    "zero_spread": "当日差归零", "keep_outgoing": "当日差取移出值", "prior_roster": "沿用上月名单",
    "top_changes": "领涨新进数", "stable_changes": "低波新进数", "group": "分组", "n": "样本数",
    "episodes": "行情段数", "start": "起点", "last": "截至", "days": "熊市天数", "valid": "可比天数",
    "n_flips": "翻多数", "lead_flips": "现役仍空次数", "lead_dates": "多空分歧日",
    "exclude": "剔除月份", "account": "账户", "sharpe": "夏普", "annual": "算术年化", "drawdown": "最大回撤",
}
for horizon in (5, 20):
    for key, label in {"spot": "宽基", "gap": "切换减现役", "switch": "切换", "ew": "现役",
                       "n": "成熟数", "up": "上涨数", "mean": "宽基均值", "median": "宽基中位数",
                       "beats": "切换胜出数", "avg_gap": "期货差均值"}.items():
        LABELS[key + str(horizon)] = f"{horizon}日{label}"


def workbook(path, frames):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    pct = {"market20", "industry_up_5", "previous_up_5", "stock_up", "top", "stable", "spread",
           "out20", "relative20", "mean40", "switch_lead", "ew_lead", "lead_gap", "spot_to_date",
           "annual", "drawdown"}
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        sheets = ["熊市翻多", "机制拆解", "条件比较", "熊市分段", "月份集中度", "事后观察连续四日", "相对净值分解"]
        for name, frame in zip(sheets, frames.values()):
            frame.rename(columns=LABELS).to_excel(writer, sheet_name=name, index=False)
            ws = writer.sheets[name]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for i, key in enumerate(frame, 1):
                letter = get_column_letter(i)
                ws.column_dimensions[letter].width = 26 if key == "group" else max(15, 2*len(LABELS[key])+4)
                header, *values = ws[letter]
                header.font = Font(bold=True, color="FFFFFF")
                header.fill = PatternFill("solid", fgColor="164461")
                for c in values:
                    if c.is_date:
                        c.number_format = "yyyy-mm-dd"
                    elif key in pct or key.startswith(("spot", "gap", "switch", "ew_", "ew5", "ew20", "mean", "median", "avg_gap")):
                        c.number_format = "0.00%;[Red]-0.00%;0.00%"
                    elif isinstance(c.value, float):
                        c.number_format = "0.0000"


def run(dest, frozen=None):
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "run"
        inputs, outputs = out / "inputs", out / "outputs"
        inputs.mkdir(parents=True)
        outputs.mkdir()
        shutil.copyfile(PLAN, inputs / "plan.md")
        d = build(inputs, frozen)
        frames = tables(d)
        d.to_parquet(outputs / "daily.parquet")
        for name, frame in frames.items():
            frame.to_csv(outputs / (name + ".csv"), index=False)
        workbook(outputs / "熊市翻多与机制.xlsx", frames)
        scripts = [Path(__file__).resolve(), ROOT / "backtest/industry_switch.py",
                   ROOT / "backtest/industry_hierarchy_cycle.py", ROOT / "backtest/industry_cycle.py",
                   ROOT / "backtest/intraday_flow_pilot.py", ROOT / "signals/equal_weight/generate_signal.py"]
        write_manifest(out, {"status": "complete", "cutoff": CUTOFF, "observations": len(d),
                             "flips": len(frames["events"]), "scope": "exploratory",
                             "sources": [artifact_record(p, ROOT) for p in SOURCES + scripts],
                             "artifacts": [artifact_record(f, out) for f in sorted(out.glob("*/*"))]})
        out.rename(dest)
    print(frames["events"].to_string(index=False))
    print(frames["groups"].round(4).to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--amount", type=Path, help="use a frozen amount.csv for offline replay")
    args = parser.parse_args()
    run(args.output, args.amount)
