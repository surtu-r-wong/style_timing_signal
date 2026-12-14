"""Paired, ex-post constituent attribution for the two broad index targets."""

from pathlib import Path

import numpy as np
import pandas as pd

from backtest.index_rebalance_inputs import CODES, END

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "backtest/output/runs"
BASE = RUNS / "20261208-industry-cycle-r2/inputs"
STOCK = RUNS / "20261211-stock-cycle/inputs"
SECTOR = RUNS / "20261211-defense-selection/月末行业.parquet"
QUARTERS = [
    STOCK / f"收益{q}.parquet" for q in pd.period_range("2014Q4", "2026Q4", freq="Q")
]
SPOT = BASE / "closes.csv.gz"
START = "2015-04-16"


def event_dates(calendar):
    """First trading day strictly after the second Friday, including a holiday gap."""
    fridays = pd.date_range(calendar[0], calendar[-1], freq="W-FRI")
    anchors = fridays[
        fridays.month.isin([6, 12]) & (fridays.day >= 8) & (fridays.day <= 14)
    ]
    loc = calendar.searchsorted(anchors, side="right")
    return calendar[loc[loc < len(calendar)]]


def cash_loss(actions):
    """Price-index drag. Small reference-price gaps proxy cash when the event feed is thin."""
    gap = 1 - actions.ref / actions.prev
    declared = actions.cash / actions.prev
    proxy = gap.where(gap.between(0, 0.08), 0.0)
    # Larger changes without a cash record may be splits/rights, never count them as cash.
    return declared.where(declared.between(0, 0.25) & gap.gt(0), proxy)


def stock_panel(calendar, ids):
    raw = pd.DataFrame(np.nan, index=calendar, columns=ids)
    for p in QUARTERS:
        d = pd.read_parquet(p, use_threads=False)
        dates = calendar[calendar.to_period("Q") == d.index[0].to_period("Q")]
        if not dates.isin(d.index).all():
            raise ValueError(f"calendar gap {p.name}")
        cols = d.columns.intersection(ids)
        raw.loc[dates, cols] = d.loc[dates, cols].to_numpy()
    return raw


def unit(w):
    if (w < 0).any() or not np.isfinite(w).all() or w.sum() <= 0:
        raise ValueError("invalid weights")
    return w / w.sum()


def portfolios(before, after, pre_growth, post_growth):
    """Weights at D-1 close, aligned on the union. No future weight is used for a signal."""
    old = unit(before * pre_growth)
    reset = unit(after / post_growth)
    add = (old == 0) & (reset > 0)
    drop = (old > 0) & (reset == 0)
    survivors = unit(np.where(drop, 0.0, old))
    new = np.where(add, reset, 0.0)
    swap = new + (1 - new.sum()) * survivors
    funded = old.copy()
    if drop.any():
        funded[drop] = 0.0
        funded += unit(new) * old[drop].sum()
    return old, reset, swap, funded


def drift(growth, weights):
    """Columns are independent buy-and-hold baskets. Missing marks have gross return one."""
    nav = growth @ np.column_stack(weights)
    return nav / np.vstack([np.ones(nav.shape[1]), nav[:-1]]) - 1


def sector_allocation(returns, names, old, swap):
    """Daily sector weight effect with both portfolios pooled for the sector benchmark."""
    groups, labels = pd.factorize(np.asarray(names))
    mapping = np.eye(len(labels))[groups]
    scale = (1 + returns).cumprod(axis=0)
    gross = np.vstack([np.ones(len(names)), scale[:-1]])
    a, b = (gross * w / (gross @ w)[:, None] for w in (old, swap))
    total = (a + b) @ mapping
    pnl = ((a + b) * returns) @ mapping
    benchmark = np.divide(pnl, total, out=np.zeros_like(total), where=total > 0)
    return (((b - a) @ mapping) * benchmark).sum(axis=1)


def estimate(period, begin, anchor, before, after):
    a = period.loc[period.index < begin].fillna(0.0).to_numpy()
    b = period.loc[begin:].fillna(0.0).to_numpy()
    cumulative = (1 + b).cumprod(axis=0)
    w = portfolios(before, after, (1 + a).prod(axis=0), cumulative[anchor])
    old, reset, swap, funded = drift(cumulative, w).T
    return w, dict(
        old=old,
        reset=reset,
        swap=swap,
        impact=swap - old,
        all_weights=reset - old,
        funded=funded - old,
    )


def interim_changes(panel, end, fresh, snapshots):
    """Reset membership only after a changed snapshot, never backdate interim changes."""
    start = panel.index.get_loc(end) + 1
    values = 1 + panel.fillna(0.0).to_numpy()
    w = unit(fresh)
    impact = np.zeros(len(panel))
    actual = np.zeros(len(panel))
    records = []
    for date, s in snapshots.groupby("date"):
        proposed = s.set_index("code").w
        if set(proposed.index) == set(panel.columns[w > 0]):
            continue
        imputed = proposed.isna().sum()
        if imputed == 1 and 0 < 1 - proposed.sum() < 0.002:
            proposed = proposed.fillna(1 - proposed.sum())
        if not proposed.gt(0).all() or len(proposed) != (w > 0).sum():
            raise ValueError("incomplete interim membership")
        i = panel.index.searchsorted(date, side="right")
        if i == len(panel):
            break
        growth = values[start:i].cumprod(axis=0)
        if i > start:
            actual[start:i] = drift(growth, [w])[:, 0]
            w = unit(w * growth[-1])
        new = unit(proposed.reindex(panel.columns, fill_value=0.0).to_numpy())
        keep = (w > 0) & (new > 0)
        incoming = np.where(w == 0, new, 0.0)
        records.append(
            dict(
                snapshot=date,
                first=panel.index[i],
                added=int((incoming > 0).sum()),
                weight=incoming.sum(),
                imputed=int(imputed),
                entries="|".join(panel.columns[incoming > 0]),
                departures="|".join(panel.columns[(w > 0) & ~keep]),
            )
        )
        w = unit(np.where(keep, w, 0.0)) * (1 - incoming.sum()) + incoming
        start = i
    if records:
        actual[start:] = drift(values[start:].cumprod(axis=0), [w])[:, 0]
        j = panel.index.get_loc(end) + 1
        impact[j:] = actual[j:] - drift(values[j:].cumprod(axis=0), [unit(fresh)])[:, 0]
    return impact, records


def single_event(raw, actions, snapshots, sector, exits, begin, stop, code):
    cal = raw.index
    month = begin.to_period("M")
    base = cal[cal.to_period("M") == month - 1][-1]
    end = cal[cal.to_period("M") == month][-1]
    pairs = []
    for m, t in [(month - 1, base), (month, end)]:
        frame = snapshots[snapshots.date.dt.to_period("M") == m]
        date = frame.date.max()
        w = frame.loc[frame.date.eq(date)].set_index("code").w
        if (
            date < t
            or len(w) != CODES[code]
            or w.index.has_duplicates
            or not w.gt(0).all()
            or abs(w.sum() - 1) > 0.003
        ):
            raise ValueError(f"invalid month-end anchor {code} / {t}")
        pairs.append(w)
    before, after = pairs
    interim = snapshots[(snapshots.date > end) & (snapshots.date < stop)]
    ids = before.index.union(after.index).union(interim.code.unique())
    prior, fresh = [s.reindex(ids, fill_value=0.0).to_numpy() for s in pairs]
    selected = cal[(cal > base) & (cal < stop)]
    gross_panel = raw.loc[selected[0] : selected[-1]].loc[:, ids]
    adj = actions[actions.date.isin(selected) & actions.code.isin(ids)]
    values = gross_panel.to_numpy(copy=True)
    i, j = selected.get_indexer(adj.date), ids.get_indexer(adj.code)
    values[i, j] = (1 + values[i, j]) * (1 - cash_loss(adj).to_numpy()) - 1
    portion = pd.DataFrame(values, index=selected, columns=ids)
    days = selected[selected >= begin]
    anchor = days.get_loc(end)
    weights, effects = estimate(portion, begin, anchor, prior, fresh)
    old, reset, swap, _ = weights
    _, gross = estimate(gross_panel, begin, anchor, prior, fresh)
    out = pd.DataFrame(effects, index=days)
    out["gross"] = gross["impact"]
    out["after_month"] = out.impact.where(days > end, 0.0)
    out["event"] = begin
    out["age"] = np.arange(len(days))
    adds, drops = (prior == 0) & (fresh > 0), (fresh == 0) & (prior > 0)
    marks = portion.loc[days]
    out["interim"], records = interim_changes(marks, end, fresh, interim)
    out["combined"] = out.impact + out.interim
    if (
        marks.loc[:, (prior + fresh) > 0].abs().max().max() >= 1
        or (marks <= -1).any().any()
    ):
        raise ValueError(f"inspect extreme stock return at {begin} {code}")
    missing = marks.isna().to_numpy()
    # Stress: remove names already known ex post to delist during a holding interval.
    gone = ids.isin(exits.loc[exits.date.between(begin, days[-1]), "code"])
    if gone.any():
        reduced = [unit(np.where(gone, 0.0, w)) for w in [old, swap]]
        nav = (1 + marks.fillna(0.0).to_numpy()).cumprod(axis=0)
        no_exit = drift(nav, reduced)
        out["no_exit"] = no_exit[:, 1] - no_exit[:, 0]
    else:
        out["no_exit"] = out.impact
    names = sector.loc[base].reindex(ids).fillna("未分类")
    out["allocation"] = sector_allocation(
        marks.fillna(0.0).to_numpy(), names, old, swap
    )
    comp = pd.DataFrame({"old": old, "swap": swap, "reset": reset}, index=ids)
    industries = comp.groupby(names).sum().rename_axis("sector")
    delta = industries["swap"] - industries.old
    industries["change"] = delta
    interval = begin >= pd.Timestamp(START)
    summary = dict(
        index=CODES[code],
        event=begin,
        included_event=interval,
        last=days[-1],
        days=len(days),
        pre=base,
        post=end,
        added=int(adds.sum()),
        removed=int(drops.sum()),
        incoming=reset[adds].sum(),
        outgoing=old[drops].sum(),
        turnover=abs(swap - old).sum() / 2,
        sector_turnover=delta.abs().sum() / 2,
        largest_sector=delta.abs().idxmax(),
        sector_move=delta.loc[delta.abs().idxmax()],
        unclassified=comp.loc[names.eq("未分类"), ["old", "swap"]].sum().max(),
        missing_old=(missing @ old).mean(),
        missing_new=(missing @ reset).mean(),
        never_traded_old=old[missing.all(axis=0)].sum(),
        never_traded_new=reset[missing.all(axis=0)].sum(),
        delist_old=old[gone].sum(),
        delist_new=reset[gone].sum(),
    )
    for h in (1, 5, 20, 60, len(days)):
        key = "cycle" if h == len(days) else str(h)
        summary["gap_" + key] = (1 + out["swap"].iloc[:h]).prod() - (
            1 + out.old.iloc[:h]
        ).prod()
    changes = comp.loc[adds | drops].copy()
    changes["sector"] = names
    changes["side"] = np.where(changes.old.eq(0), "in", "out")
    return (
        out,
        summary,
        changes.rename_axis("code")
        .reset_index()
        .assign(event=begin, index=CODES[code]),
        industries.reset_index().assign(event=begin, index=CODES[code]),
        records,
    )


def reconstruct(inputs, dest):
    px = pd.read_csv(
        SPOT, index_col="date", parse_dates=True, usecols=["date", *CODES]
    ).loc["2014-11":END]
    official = px.pct_change(fill_method=None)
    cal = px.index
    members = pd.read_parquet(inputs / "members.parquet")
    ids = pd.Index(sorted(members.code.unique()))
    raw = stock_panel(cal, ids)
    actions = pd.read_parquet(inputs / "actions.parquet")
    sector = pd.read_parquet(SECTOR, use_threads=False)
    exits = pd.read_parquet(inputs / "exits.parquet")
    dates = event_dates(cal)
    rows, changes, sectors, results, interim = [], [], [], {}, []
    for code, n in CODES.items():
        snapshots = members[members.idx.eq(code)]
        parts = []
        for begin, stop in zip(dates, [*dates[1:], cal[-1] + pd.Timedelta(days=1)]):
            out, summary, names, groups, records = single_event(
                raw, actions, snapshots, sector, exits, begin, stop, code
            )
            interim.extend(dict(index=n, **row) for row in records)
            parts.append(out)
            rows.append(summary)
            changes.append(names)
            sectors.append(groups)
        df = pd.concat(parts)
        pd.testing.assert_index_equal(df.index, cal[cal >= dates[0]])
        df["official"] = official[code]
        df["official_less_old"] = df.official - df.old
        if df.isna().any().any():
            raise ValueError(f"incomplete index results {code}")
        results[n] = df
    data = pd.concat(results, axis=1)
    pd.DataFrame(interim).to_csv(dest / "interim.csv", index=False)
    cross = pd.concat(changes, ignore_index=True)
    cross["migration"] = cross.duplicated(["event", "code"], keep=False)
    cross.to_csv(
        dest / "changes.csv.gz", index=False, compression={"method": "gzip", "mtime": 0}
    )
    pd.concat(sectors, ignore_index=True).to_csv(dest / "sectors.csv", index=False)
    event = pd.DataFrame(rows)
    migration = (
        cross[cross.migration & cross.side.eq("in")].groupby(["event", "index"]).size()
    )
    event = event.join(migration.rename("from_other"), on=["event", "index"])
    event["from_other"] = event.from_other.fillna(0).astype(int)
    # Equal notional on both legs. A crossing name offsets the lesser of the two trades.
    moved = cross[cross.migration]
    paired = moved.groupby(["event", "code"])[["old", "swap"]].sum()
    if not (paired > 0).all().all():
        raise ValueError("migration must have both an entry and an exit")
    offset = 0.5 * paired.min(axis=1).groupby(level=0).sum()
    event["blend_offset"] = event.event.map(offset).fillna(0.0)
    event.to_csv(dest / "events.csv", index=False)
    data.to_parquet(dest / "baskets.parquet")
    return data.loc[START:]
