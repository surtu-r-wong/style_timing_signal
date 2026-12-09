"""Event study of A-share follow-through days. All event rules use closing information."""
import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.follow_through_inputs import CODES, END, START
from backtest.run_manifest import artifact_record, write_manifest

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "data_fixes/2026-08-13-index-000300-backfill/000300.csv"
PLAN = ROOT / "docs/plans/2026-12-08-a-share-follow-through.md"
SPLIT = pd.Timestamp("2021-01-11")
DAYS = 20
ARMS = ("day4", "ftd", "ftd_pass", "ftd_reject", "ftd_unknown")


def breadth_series(counts, sessions):
    b = counts.reindex(sessions).copy()
    assert (counts.advances + counts.declines + counts.flat == counts.active).all()
    assert ((counts.lows20 <= counts.eligible20) & (counts.eligible20 <= counts.adjusted)).all()
    assert ((counts.above200 <= counts.eligible200) & (counts.eligible200 <= counts.adjusted)).all()
    moving = b.advances + b.declines
    b["valid"] = (
        (b.active >= 500) & (b.active >= .80 * b.active.shift().rolling(20).median())
        & (b.adjusted >= .95 * b.active) & (moving >= .5 * b.active) & (b.eligible20 >= 500)
    )
    ratio = (b.advances / moving).where(b.valid)
    segment = (~b.valid).cumsum()
    b["advance_ema10"] = ratio.groupby(segment).transform(
        lambda s: s.ewm(span=10, adjust=False, min_periods=10).mean()
    )
    b["low_share"] = (b.lows20 / b.eligible20).where(b.valid)
    b["above200_share"] = (b.above200 / b.eligible200).where(b.valid & (b.eligible200 >= 500))
    past = b.advance_ema10.groupby(segment).transform(lambda s: s.shift().rolling(10).min())
    prior = b.advance_ema10.shift()
    # Only the crossing day is marked as a thrust.
    b["zweig"] = ((past < .40) & (prior <= .615) & (b.advance_ema10 > .615)).where(past.notna())
    return b


def episodes(bars):
    """Input is one uninterrupted sequence of valid index bars."""
    peak = bars.close.shift().rolling(60).max()
    ratios = bars.close / peak
    records = []
    current = day1 = None
    for t in range(60, len(bars)):
        ratio = ratios.iat[t]
        if current is None:
            if ratio > .90:
                continue
            current = dict(start=t, end=None, day4=None, ftd=None)
            records.append(current)
            day1 = None
        close = bars.close.iat[t]
        if day1 is None:
            upper_half = bars.high.iat[t] > bars.low.iat[t] and close >= (bars.high.iat[t] + bars.low.iat[t]) / 2
            if close > bars.close.iat[t - 1] or upper_half:
                day1 = t
        elif close < bars.low.iat[day1]:
            day1 = None
        if day1 is not None and t - day1 >= 3:
            if current["day4"] is None:
                current["day4"] = (t, day1)
            if current["ftd"] is None and close >= 1.01 * bars.close.iat[t - 1] and bars.volume.iat[t] > bars.volume.iat[t - 1]:
                current["ftd"] = (t, day1)
        if ratio >= .95:
            current["end"] = t
            current = None
    return records


def breadth_decision(b, signal, origin):
    ema = b.at[signal, "advance_ema10"]
    low = b.at[signal, "low_share"]
    first_low = b.at[origin, "low_share"]
    if pd.isna([ema, low, first_low]).any():
        return "unknown"
    return "pass" if ema > .50 and low < first_low else "reject"


def valid_bars(b):
    return (b.notna().all(axis=1) & np.isfinite(b).all(axis=1) & (b.low > 0) & (b.volume > 0)
            & (b.low <= b[["open", "close"]].min(axis=1)) & (b.high >= b[["open", "close"]].max(axis=1)))


def event_rows(code, bars, breadth):
    valid = valid_bars(bars)
    rows = []
    for _, run in bars[valid].groupby((~valid).cumsum()[valid]):
        for episode in episodes(run):
            start = run.index[episode["start"]]
            last = run.index[-1] if episode["end"] is None else run.index[episode["end"]]
            period = "holdout" if start >= SPLIT else "pilot"
            if start < SPLIT <= last:
                period = "boundary"
            for arm in ("day4", "ftd"):
                row = dict(code=code, start=start, end=last if episode["end"] is not None else pd.NaT,
                           period=period, arm=arm, breadth="unknown", status="no_signal")
                rows.append(row)
                if episode[arm] is None:
                    if episode["end"] is None:
                        row["status"] = "open_or_interrupted"
                    continue
                i, j = episode[arm]
                day, origin = run.index[i], run.index[j]
                decision = breadth_decision(breadth, day, origin)
                row.update(signal=day, day1=origin, attempt_day=i-j+1, breadth=decision,
                           signal_low=run.low.iat[i], ema10=breadth.at[day, "advance_ema10"],
                           lows_day1=breadth.at[origin, "low_share"], lows_signal=breadth.at[day, "low_share"],
                           pct_above200=breadth.at[day, "above200_share"], zweig=breadth.at[day, "zweig"])
                if i + DAYS >= len(run):
                    row["status"] = "pending" if run.index[-1] == bars.index[-1] else "data_gap"
                    continue
                future = run.iloc[i + 1:i + DAYS + 1]
                entry = future.open.iat[0]
                row.update(status="mature", entry_day=future.index[0], end20=future.index[-1],
                           entry_open=entry, exit_close=future.close.iat[-1],
                           ret20=future.close.iat[-1] / entry - 1,
                           failed20=bool((future.close < run.low.iat[i]).any()),
                           mae20=min(0., future.low.min() / entry - 1))
                if start < SPLIT <= future.index[-1]:
                    row["period"] = "boundary"
    return rows


def cluster_holdout(events):
    """Connected components of overlapping observed FTD outcome windows."""
    events = events.copy()
    events["market_window"] = pd.NA
    subset = events[(events.arm == "ftd") & (events.period == "holdout") & (events.status == "mature")]
    number, end = 0, pd.Timestamp.min
    for event in subset.sort_values("entry_day").itertuples():
        if event.entry_day > end:
            number += 1
        end = max(end, event.end20)
        events.at[event.Index, "market_window"] = number
    return events


def summaries(events):
    rows = []
    for (code, period), group in events.groupby(["code", "period"]):
        for arm in ARMS:
            base, _, condition = arm.partition("_")
            cases = group[group.arm == base]
            if condition:
                cases = cases[cases.signal.notna() & (cases.breadth == condition)]
            mature = cases[cases.status == "mature"]
            rows.append(dict(code=code, period=period, arm=arm, episodes=group.start.nunique(),
                             signals=int(cases.signal.notna().sum()), mature=len(mature),
                             pending=int(cases.status.isin(["pending", "data_gap"]).sum()),
                             failed=int(mature.failed20.sum()), positive=int((mature.ret20 > 0).sum()),
                             failure_rate=mature.failed20.mean(), mean_ret=mature.ret20.mean(),
                             median_ret=mature.ret20.median(), median_mae=mature.mae20.median()))
    return pd.DataFrame(rows)


def compare_waiting(events):
    key = ["code", "period", "start"]
    mature = events[events.status == "mature"].set_index(key)
    measures = ["signal", "ret20", "failed20", "mae20"]
    pairs = mature[mature.arm == "day4"][measures].join(
        mature[mature.arm == "ftd"][measures], how="inner", lsuffix="_day4", rsuffix="_ftd"
    )
    pairs["later_confirmation"] = pairs.signal_ftd > pairs.signal_day4
    pairs["return_difference"] = pairs.ret20_ftd - pairs.ret20_day4
    return pairs.reset_index()


def read_dates(path):
    return pd.read_csv(path, parse_dates=["day"]).set_index("day").sort_index()


def run_study(inputs, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp) / "run"
        frozen = folder / "inputs"
        shutil.copytree(inputs, frozen)
        results = folder / "outputs"
        results.mkdir()
        logs = folder / "logs"
        logs.mkdir()
        shutil.copy2(PLAN, frozen / "plan.md")
        shutil.copy2(PILOT, frozen / "pilot.csv")
        for name in ("follow_through.py", "follow_through_inputs.py"):
            shutil.copy2(ROOT / "backtest" / name, frozen / name)
        shutil.copy2(ROOT / "tests/test_follow_through.py", frozen / "test_follow_through.py")

        bars = read_dates(frozen / "bars.csv")
        counts = read_dates(frozen / "counts.csv")
        cal = read_dates(frozen / "calendar.csv")
        if counts.index.has_duplicates or cal.index.has_duplicates or set(bars.code) != set(CODES):
            raise ValueError("unexpected daily input keys")
        calendar_days = cal.index[cal.is_open.eq(True)]
        # Keep index receipts even if the secondary futures calendar disagrees.
        # Stock-only records on known closed days are not trading sessions.
        unknown_calendar = counts.index[cal.is_open.reindex(counts.index).isna()]
        sessions = calendar_days.union(bars.index.unique()).union(unknown_calendar).sort_values()
        sessions = sessions[sessions <= pd.Timestamp(END)]
        dates = sessions[sessions >= pd.Timestamp(START)]
        breadth = breadth_series(counts, sessions)
        breadth.to_csv(results / "breadth_daily.csv", index_label="day")
        audit = pd.DataFrame(index=dates)
        audit["calendar_open"] = cal.is_open.reindex(dates)
        audit["stock_counts"] = dates.isin(counts.index)
        all_rows = []
        for code in CODES:
            prices = bars[bars.code == code].drop(columns="code").reindex(dates)
            audit[code] = valid_bars(prices)
            all_rows.extend(event_rows(code, prices, breadth))
        audit["breadth_valid"] = breadth.valid.reindex(dates)
        audit.to_csv(results / "coverage.csv", index_label="day")
        events = cluster_holdout(pd.DataFrame(all_rows))
        events.to_csv(results / "events.csv", index=False)
        compare_waiting(events).to_csv(results / "paired_events.csv", index=False)
        summary = summaries(events)
        summary.to_csv(results / "summary.csv", index=False)

        pilot = pd.read_csv(frozen / "pilot.csv", skiprows=5, parse_dates=["Date"]).set_index("Date")
        pilot = pilot[["open", "high", "low", "close", "volume"]]
        source_bars = bars[bars.code == CODES[0]].loc[pilot.index[0]:pilot.index[-1], pilot.columns]
        pd.testing.assert_frame_equal(pilot, source_bars, check_names=False, check_dtype=False,
                                      check_exact=True)
        anchor = pd.DataFrame(event_rows(CODES[0], pilot, breadth))
        anchor_summary = summaries(anchor).set_index("arm")
        values = [int(anchor_summary.at["day4", "mature"]), int(anchor_summary.at["day4", "positive"]),
                  int(anchor_summary.at["ftd", "mature"]), int(anchor_summary.at["ftd", "positive"]),
                  int(anchor_summary.at["ftd", "failed"])]
        if values != [9, 5, 9, 4, 5]:
            raise ValueError(f"pilot regression: {values}")
        cols = ["start", "arm", "day1", "signal", "failed20", "ret20", "mae20"]
        match = events[(events.code == CODES[0]) & (events.period == "pilot")]
        pd.testing.assert_frame_equal(anchor[cols].reset_index(drop=True), match[cols].reset_index(drop=True),
                                      check_dtype=False, atol=1e-6, rtol=1e-6)
        qualified = []
        for code in CODES:
            groups = summary[(summary.code == code) & (summary.period == "holdout")].set_index("arm")
            yes, no = groups.loc["ftd_pass"], groups.loc["ftd_reject"]
            if (min(yes.mature, no.mature) >= 5 and yes.failure_rate < no.failure_rate
                    and yes.median_mae >= no.median_mae and yes.median_ret >= no.median_ret):
                qualified.append(code)
        checks = dict(pilot_counts=values, pg_matches_wind_pilot=True, pilot_bars=len(pilot), sessions=len(dates),
                      date_range=[str(dates[0].date()), str(dates[-1].date())],
                      invalid_index_days={c: int((~audit[c]).sum()) for c in CODES},
                      invalid_breadth_days=int((~audit.breadth_valid).sum()),
                      calendar_open_days=int(audit.calendar_open.eq(True).sum()),
                      stock_only_closed_dates=[str(d.date()) for d in counts.index.difference(sessions)],
                      index_session_disagreements={c: int((audit[c] != audit.calendar_open.eq(True)).sum())
                                                   for c in CODES},
                      holdout_windows=int(events.market_window.nunique()),
                      qualified_indices=qualified, proceed_to_etf=len(qualified) >= 2)
        (logs / "checks.json").write_text(json.dumps(checks, indent=2) + "\n")
        files = sorted(path for path in folder.rglob("*") if path.is_file())
        write_manifest(folder, dict(status="complete", artifacts=[artifact_record(path, folder) for path in files]))
        folder.rename(output)
    return checks


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--inputs", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(run_study(args.inputs, args.output), indent=2))
