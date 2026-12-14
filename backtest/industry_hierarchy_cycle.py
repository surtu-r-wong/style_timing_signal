"""Evaluate office industry histories with edition resets and observed-only monthly rankings."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.industry_cycle import (BASE, LOOKBACKS, SIZES, calculate_accounts, futures_market,
                                     market_forward, score_pair, stats)
from backtest.industry_cycle_inputs import ROOT, SPOT
from backtest.industry_hierarchy_inputs import BASELINE
from backtest.metrics import sharpe
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff
from backtest.run_manifest import artifact_record, write_manifest


PERIODS = {"train": ("2016-01-01", "2020-12-31"), "validation": ("2021-01-01", "2023-12-31"),
           "late": ("2024-01-01", "2026-12-08"), "full": ("2016-01-01", "2026-12-08")}


def baskets(returns, length, sizes):
    """Keep the original members for every held day, even if a quote disappears."""
    returns = returns.sort_index(axis=1)
    if (returns <= -1).any().any():
        raise ValueError("invalid industry return")
    index, values = returns.index, returns.to_numpy(dtype=float)
    mom = np.log1p(returns).rolling(length).sum().to_numpy()
    vol = returns.rolling(length).std().to_numpy()
    names = returns.columns.to_numpy()
    starts = np.where(index.to_period("M")[1:] != index.to_period("M")[:-1])[0]+1
    leg_arrays = {n: np.full((len(index),3), np.nan) for n in sizes}
    rosters = []
    for start, end in zip(starts, [*starts[1:], len(index)]):
        last = start-1
        eligible = np.where(np.isfinite(vol[last]) & np.isfinite(mom[last]))[0]
        ranks = eligible[np.argsort(-mom[last,eligible], kind="stable")]
        stable = eligible[np.argsort(vol[last,eligible], kind="stable")]
        for n in sizes:
            if len(eligible) < 2*n:
                continue
            groups = (ranks[:n], stable[:n], ranks[-n:])
            for k, members in enumerate(groups):
                leg_arrays[n][start:end,k] = values[start:end,members].mean(axis=1)
            rosters.append(dict(ranked_on=index[last], first_return=index[start], eligible=len(eligible), n=n,
                                top="|".join(names[groups[0]]), stable="|".join(names[groups[1]]),
                                bottom="|".join(names[groups[2]])))
    return {n: pd.DataFrame(a, index=index, columns=["top","stable","bottom"])
            for n, a in leg_arrays.items()}, rosters


def available_scores(legs, comparator):
    both = legs[["top", comparator]].notna().all(axis=1)
    changes = both.ne(both.shift()).cumsum()
    pieces = {p: [] for p in BASE}
    for _, block in legs[both].groupby(changes[both]):
        if len(block) <= 138:
            continue
        for pool, score in score_pair(block, comparator).items():
            pieces[pool].append(score)
    return {p: pd.concat(v) for p, v in pieces.items() if v}


def simulate(inputs, baseline, result):
    catalog = pd.read_csv(inputs/"segments.csv", dtype={"edition":str})
    px = pd.read_csv(baseline/"closes.csv.gz", usecols=["date",*SPOT], index_col="date", parse_dates=True)
    market = px.pct_change(fill_method=None).mean(axis=1, skipna=False)
    inc = pd.read_csv(baseline/"incumbents.csv", index_col="date", parse_dates=True)
    quotes = pd.read_csv(baseline/"contracts.csv.gz", parse_dates=["date"])
    future = futures_market(quotes, px.index)
    rows, intervals, gaps = [], [], []
    roster_dir = result/"rosters"
    daily_dir = result/"daily"
    roster_dir.mkdir()
    daily_dir.mkdir()
    for family, group in catalog.groupby("family"):
        frames = {p: [] for p in BASE}
        rosters, specs = [], {}
        for seg in group.sort_values("first").itertuples():
            ret = pd.read_parquet(inputs/seg.file)
            if ret.index.has_duplicates or not ret.index.equals(px.loc[seg.first:seg.last].index):
                raise ValueError(f"calendar mismatch in {seg.file}")
            part = {p: {} for p in BASE}
            for length in LOOKBACKS:
                sizes = [n for n in SIZES if 2*n <= ret.shape[1]]
                legs, selections = baskets(ret, length, sizes)
                rosters.extend(dict(**r, edition=seg.edition, lookback=length) for r in selections)
                for n in sizes:
                    for comp in ("stable","bottom"):
                        rule = f"{length}_{n}_{comp}"
                        specs[rule] = dict(lookback=length, n=n, comparator=comp)
                        for pool, score in available_scores(legs[n], comp).items():
                            part[pool][rule] = score
            for pool, scores in part.items():
                frames[pool].append(pd.DataFrame(scores).reindex(ret.index))
        pd.DataFrame(rosters).to_parquet(roster_dir/(family+".parquet"), index=False)
        for pool in BASE:
            scores = pd.concat(frames[pool]).sort_index()
            if not scores.index.is_unique:
                raise ValueError("overlapping editions for "+family)
            end = scores.index.max()
            scores = scores.reindex(px.index)
            # Match the available incumbent dates; the futures market has its own inception.
            scores.loc[inc[BASE[pool]].reindex(scores.index).isna(), :] = np.nan
            sides, daily, turn = calculate_accounts(scores, pool, inc, market, future)
            pd.concat({"side": sides, "net": daily}, axis=1).to_parquet(daily_dir/f"{pool}-{family}.parquet")
            for rule, spec in specs.items():
                valid = scores[rule].dropna() if rule in scores else pd.Series(dtype=float)
                if valid.empty:
                    gaps.append(dict(pool=pool, family=family, rule=rule, reason="insufficient continuous history"))
                    continue
                start_idx = px.index.get_loc(valid.index[0])+2
                if start_idx >= len(px): continue
                for window, (begin, stop) in PERIODS.items():
                    begin = max(pd.Timestamp(begin), px.index[start_idx])
                    stop = min(pd.Timestamp(stop), end)
                    days = daily.loc[begin:stop].index
                    if len(days)<2: continue
                    forward = market_forward(market.loc[:stop]).reindex(days)
                    sign = sides.loc[days,rule]
                    z = stats(daily.loc[days,rule], turn.loc[days,rule], forward, sign)
                    baseline_ret = daily.loc[days,"incumbent"]
                    b = sharpe(baseline_ret)
                    rows.append(dict(pool=pool,family=family,rule=rule,window=window,**spec,
                                     start=days[0],end=days[-1],sessions=len(days),signal_days=sign.count(),**z,
                                     incumbent_sharpe=b, delta_sharpe=z["sharpe"]-b,
                                     incumbent_annual=baseline_ret.mean()*245))
                    if window=="late" and rule=="126_3_stable" and len(days)>=40:
                        ci=paired_block_bootstrap_sharpe_diff(daily.loc[days,rule],baseline_ret,block=20,n=4000,seed=1209)
                        intervals.append(dict(pool=pool,family=family,rule=rule,start=days[0],end=days[-1],**ci))
        print("tested", family, flush=True)
    grid = pd.DataFrame(rows)
    grid.to_csv(result/"grid.csv",index=False)
    pd.DataFrame(intervals).to_csv(result/"fixed_rule_intervals.csv",index=False)
    pd.DataFrame(gaps,columns=["pool","family","rule","reason"]).to_csv(result/"insufficient_history.csv",index=False)
    grid[grid.window.eq("late")].groupby(["pool","family","comparator","sessions"]).agg(
        configurations=("rule","size"),beat_incumbent=("delta_sharpe",lambda a:a.gt(0).sum()),
        median_delta_sharpe=("delta_sharpe","median"),median_next20_gap=("next20_gap","median")
    ).to_csv(result/"late_by_family.csv")


def run(inputs, baseline, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        result = Path(tmp)/"result"
        result.mkdir()
        simulate(inputs, baseline, result)
        write_manifest(result,dict(scope="tested delivered and reconstructible subsets", end="2026-12-08",
                                   input_path=str(inputs.resolve()), input_manifest=artifact_record(inputs/"manifest.json",inputs),
                                   baseline=[artifact_record(baseline/f,baseline) for f in ("closes.csv.gz","incumbents.csv","contracts.csv.gz")],
                                   code=[artifact_record(ROOT/f,ROOT) for f in (
                                       "backtest/industry_hierarchy_cycle.py","backtest/industry_hierarchy_inputs.py",
                                       "backtest/industry_cycle.py","backtest/metrics.py","backtest/momentum_scan.py",
                                       "signals/equal_weight/generate_signal.py","backtest/intraday_flow_pilot.py",
                                       "backtest/paired_bootstrap.py")],
                                   files=[artifact_record(f,result) for f in sorted(result.rglob("*")) if f.is_file()]))
        result.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.inputs, args.baseline, args.output)
