"""Replay the archived industry accounts with each regular index review delayed one round."""

import argparse
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pyarrow as pa

from backtest.index_rebalance import (
    BASE,
    END,
    QUARTERS,
    ROOT,
    RUNS,
    SECTOR,
    SPOT,
    START,
    reconstruct,
)
from backtest.industry_cycle import futures_market, market_forward, spot_account
from backtest.index_rebalance_report import chart, workbook
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ANN, ann_return, max_drawdown, sharpe
from backtest.run_manifest import artifact_record, write_manifest

GRID = RUNS / "20261209-industry-hierarchy-backtest"
FIVE = RUNS / "20261213-industry-five-day-r1/outputs/daily.parquet"
CONTRACTS = BASE / "contracts.csv.gz"
PLAN = ROOT / "docs/plans/2026-12-14-index-rebalance.md"
EXTRA = ["hybrid20", "citic40d"]
POOLS = {"spot": "现货", "futures": "期货"}
CORE = [
    "现役",
    "中信一级_整段切换",
    "中信一级_翻多五日",
    "中信一级_缓和五日",
    "申万一级_翻多五日",
]
FIXED = {
    "CITIC_L1": {"252_8_stable": "中信一级252×8", "126_3_stable": "中信一级126×3"},
    "SW_L3": {"126_3_stable": "申万三级126×3"},
    "CSI_L2": {"126_8_stable": "中证二级126×8"},
}
ALT = [
    "impact",
    "all_weights",
    "funded",
    "gross",
    "after_month",
    "no_exit",
    "allocation",
    "official_less_old",
    "interim",
    "combined",
]


def distance(days, events):
    locations = days.get_indexer(events)
    if (locations < 0).any():
        raise ValueError("event outside account calendar")
    diff = np.arange(len(days))[:, None] - locations
    return pd.Series(
        diff[np.arange(len(days)), np.abs(diff).argmin(axis=1)], index=days
    )


def periods(days):
    return {
        "全期": np.ones(len(days), dtype=bool),
        "2016起": days >= "2016",
        "2016至2020": (days >= "2016") & (days < "2021"),
        "2021至2023": (days >= "2021") & (days < "2024"),
        "截至2023": days < "2024",
        "2024起": days >= "2024",
        "去两月": ~days.strftime("%Y-%m").isin(["2024-02", "2026-11"]),
        "双合约": days >= "2022-07-26",
    }


def attribution(levels, w):
    # w is exposure by leg before the day's return, for a unit long account.
    a, b = levels[500], levels[1000]
    x = a[ALT].mul(w.iloc[:, 0], axis=0) + b[ALT].mul(w.iloc[:, 1], axis=0)
    x["leg500"] = a.impact * w.iloc[:, 0]
    x["leg1000"] = b.impact * w.iloc[:, 1]
    for h in (5, 20, 60):
        x[f"d{h}"] = x.impact.where(a.age < h, 0.0)
    return x


def futures_exposure(target, net, cost):
    """Previous close sized against pre-cost equity, marked today against post-cost equity."""
    return target.shift(2, fill_value=0.0) * (1 + cost / (1 + net)).shift(
        1, fill_value=1.0
    )


def replay(pool, targets, archived, levels, market):
    days = levels.index
    if (
        not targets.loc[days].index.equals(days)
        or not targets.isin([-1, 0, 1]).all().all()
    ):
        raise ValueError("invalid decision paths")
    if pool == "spot":
        blend = (levels[500].official + levels[1000].official) / 2
        # Carry both pre-listing decisions into the spot book on the first two dates.
        returns = spot_account(targets, blend.reindex(targets.index))[0].loc[days]
        exposure = targets.shift(2, fill_value=0.0).loc[days]
    else:
        books = batch_close_ledgers(market, targets, cost_bps=3.0)
        returns = pd.DataFrame({k: v.ret for k, v in books.items()})
        costs = pd.DataFrame({k: v.cost_return for k, v in books.items()})
        exposure = futures_exposure(targets, returns, costs)
        for k, book in books.items():
            np.testing.assert_allclose(
                exposure[k],
                book.net_notional.shift(1, fill_value=0.0),
                atol=1e-12,
                rtol=0,
            )
    np.testing.assert_allclose(returns, archived, atol=1e-12, rtol=0)
    return exposure


def evaluate_grid(levels, dest, market, shocks):
    specs = pd.read_csv(GRID / "grid.csv", parse_dates=["start", "end"])
    prior = pd.read_parquet(FIVE)
    pd.testing.assert_index_equal(prior.index, levels.index)
    blend = (levels[500].official + levels[1000].official) / 2
    forward = pd.DataFrame(
        {
            "actual": market_forward(blend),
            "delayed": market_forward(blend - shocks["spot"].impact),
        }
    )
    results, accounts, checks = [], {}, []
    for pool in POOLS:
        is_spot = pool == "spot"
        paths = {}
        delta = shocks[pool].impact
        for family, rows in specs.loc[specs.pool.eq(pool)].groupby("family"):
            panel = pd.read_parquet(GRID / f"daily/{pool}-{family}.parquet")
            tape = panel["side"].fillna(0.0)
            daily = panel["net"].loc[levels.index]
            decisions = tape.loc[levels.index]
            exp = replay(pool, tape if is_spot else decisions, daily, levels, market)
            checks.append(
                dict(
                    pool=pool,
                    family=family,
                    accounts=len(tape.columns),
                    days=len(daily),
                    tolerance=1e-12,
                )
            )
            adjusted = daily - exp.mul(delta, axis=0)
            combined = daily - exp.mul(shocks[pool].combined, axis=0)
            for r in rows.itertuples():
                p = daily.loc[r.start : r.end, [r.rule, "incumbent"]]
                h = adjusted.loc[r.start : r.end, [r.rule, "incumbent"]]
                s, base = sharpe(p.iloc[:, 0]), sharpe(p.incumbent)
                if (
                    len(p) != r.sessions
                    or max(abs(s - r.sharpe), abs(base - r.incumbent_sharpe)) > 1e-10
                ):
                    raise ValueError(f"grid mismatch {r.family}/{r.rule}/{r.window}")
                old, oldbase = sharpe(h.iloc[:, 0]), sharpe(h.incumbent)
                both = combined.loc[r.start : r.end, [r.rule, "incumbent"]]
                combined_gap = sharpe(both.iloc[:, 0]) - sharpe(both.incumbent)
                # T+1 close to T+21 close, always measured on the same 50/50 spot target.
                signal = panel["side"].loc[r.start : r.end, r.rule].iloc[:-21]
                f = forward.loc[signal.index]
                up, weak = f[signal.gt(0)].mean(), f[signal.le(0)].mean()
                gap = up - weak
                np.testing.assert_allclose(gap.actual, r.next20_gap, atol=1e-10, rtol=0)
                results.append(
                    dict(
                        pool=pool,
                        family=family,
                        rule=r.rule,
                        window=r.window,
                        start=r.start,
                        end=r.end,
                        days=len(h),
                        actual=s,
                        delayed=old,
                        annual_impact=ann_return(p.iloc[:, 0] - h.iloc[:, 0]),
                        gap=s - base,
                        delayed_gap=old - oldbase,
                        flip=(s > base) != (old > oldbase),
                        combined_gap=combined_gap,
                        combined_flip=(s > base) != (combined_gap > 0),
                        strong20=up.actual,
                        weak20=weak.actual,
                        gap20=gap.actual,
                        old_strong20=up.delayed,
                        old_weak20=weak.delayed,
                        old_gap20=gap.delayed,
                    )
                )
            keep = FIXED.get(family, {}).copy()
            if family == "CITIC_L1":
                keep.update({"incumbent": "现役", "always_long": "持续做多"})
            for rule, label in keep.items():
                paths[label] = (daily[rule], exp[rule], decisions[rule])
        if not is_spot:
            t, ret = prior.target[CORE], prior.net[CORE]
            exposure = replay(pool, t, ret, levels, market)
            np.testing.assert_allclose(
                paths["现役"][0], ret["现役"], atol=1e-12, rtol=0
            )
            for k in CORE:
                paths[k] = (ret[k], exposure[k], t[k])
        else:
            extra = pd.read_csv(
                dest.parent / "inputs/extra.csv", index_col="date", parse_dates=True
            )
            px = pd.read_csv(
                SPOT,
                usecols=["date", "000905.SH", "000852.SH"],
                index_col="date",
                parse_dates=True,
            )
            blend = px.pct_change(fill_method=None).mean(axis=1, skipna=False)
            extra_daily = spot_account(extra, blend.reindex(extra.index))[0]
            for k in EXTRA:
                paths[k] = (
                    extra_daily[k].loc[levels.index],
                    extra[k].shift(2).loc[levels.index],
                    extra[k].loc[levels.index],
                )
        accounts[pool] = paths
    pd.DataFrame(checks).to_csv(dest / "checks.csv", index=False)
    pd.DataFrame(results).to_csv(dest / "grid.csv", index=False)
    return accounts


def episode_interval(impact, event):
    """Resample entire review periods. Omit the left stub from 2014."""
    values = impact[event >= pd.Timestamp(START)]
    agg = values.groupby(event).agg(["sum", "size"])
    rng = np.random.default_rng(1214)
    idx = rng.integers(0, len(agg), size=(5000, len(agg)))
    samples = agg["sum"].to_numpy()[idx].sum(1) / agg["size"].to_numpy()[idx].sum(1)
    lo, hi = np.quantile(samples * ANN, [0.025, 0.975])
    omitted = ANN * (values.sum() - agg["sum"]) / (len(values) - agg["size"])
    return dict(
        rounds=len(agg),
        positive=int((agg["sum"] > 0).sum()),
        impact23=ann_return(values),
        low=lo,
        high=hi,
        leave_low=omitted.min(),
        leave_high=omitted.max(),
    )


def summarize(paths, shocks, event, dest):
    days = event.index
    offset = distance(
        days, pd.DatetimeIndex(event[event >= pd.Timestamp(START)].unique())
    )
    records, windows, cycles, uncertainty, daily = [], [], [], [], {}
    for pool, books in paths.items():
        benchmark = "现役" if "现役" in books else pool
        baseline, base_exp, _ = books[benchmark]
        base_impact = shocks[pool].impact * base_exp
        for name, (net, exp, target) in books.items():
            effects = shocks[pool].mul(exp, axis=0)
            delayed = net - effects.impact
            relative = effects.impact - base_impact
            daily[pool, name] = pd.DataFrame(
                dict(
                    actual=net,
                    delayed=delayed,
                    exposure=exp,
                    target=target,
                    impact=effects.impact,
                    relative=relative,
                )
            )
            for tag, diff in [("absolute", effects.impact), ("relative", relative)]:
                uncertainty.append(
                    dict(
                        pool=pool, rule=name, type=tag, **episode_interval(diff, event)
                    )
                )
            for start, vals in effects.groupby(event):
                dates = vals.index
                cycles.append(
                    dict(
                        pool=pool,
                        rule=name,
                        event=start,
                        days=len(vals),
                        additive=vals.impact.sum(),
                        relative=relative.loc[dates].sum(),
                        actual=(1 + net.loc[dates]).prod() - 1,
                        delayed=(1 + delayed.loc[dates]).prod() - 1,
                    )
                )
            for label, mask in periods(days).items():
                x, y, b = net.loc[mask], delayed.loc[mask], baseline.loc[mask]
                row = dict(
                    pool=pool,
                    rule=name,
                    period=label,
                    days=len(x),
                    combined_sharpe=sharpe(x - effects.combined.loc[mask]),
                    long_impact=ann_return(
                        effects.impact.where(exp > 0, 0.0).loc[mask]
                    ),
                    short_impact=ann_return(
                        effects.impact.where(exp < 0, 0.0).loc[mask]
                    ),
                    annual=ann_return(x),
                    delayed=ann_return(y),
                    sharpe=sharpe(x),
                    delayed_sharpe=sharpe(y),
                    mdd=max_drawdown(x),
                    delayed_mdd=max_drawdown(y),
                    gap=sharpe(x) - sharpe(b),
                    delayed_gap=sharpe(y) - sharpe(b - base_impact.loc[mask]),
                    relative=ann_return(relative.loc[mask]),
                    **(effects.loc[mask].mean() * ANN).to_dict(),
                )
                records.append(row)
                for width in [0, 1, 5, 10]:
                    hit = offset.loc[mask].abs() <= width
                    windows.append(
                        dict(
                            pool=pool,
                            rule=name,
                            period=label,
                            width=width,
                            removed=int(hit.sum()),
                            contribution=x[hit].sum() * ANN / len(x),
                            annual_without=ann_return(x[~hit]),
                            sharpe_without=sharpe(x[~hit]),
                            gap_without=sharpe(x[~hit]) - sharpe(b[~hit]),
                            relative_contribution=(x - b)[hit].sum() * ANN / len(x),
                        )
                    )
    for name, table in [
        ("metrics", records),
        ("windows", windows),
        ("cycles", cycles),
        ("intervals", uncertainty),
    ]:
        pd.DataFrame(table).to_csv(dest / f"{name}.csv", index=False)
    pd.concat(daily, axis=1).to_parquet(dest / "daily.parquet")


def evaluate(levels, dest):
    days = levels.index
    prices = pd.read_csv(CONTRACTS, parse_dates=["date"])
    market = futures_market(prices, days)
    w = pd.DataFrame(market["weights"], index=days).shift(1, fill_value=0.0)
    half = pd.DataFrame(0.5, index=days, columns=[0, 1])
    shocks = {"spot": attribution(levels, half), "futures": attribution(levels, w)}
    paths = evaluate_grid(levels, dest, market, shocks)
    long = pd.Series(1.0, index=days)
    for label, weights in [
        ("500", [1.0, 0.0]),
        ("1000", [0.0, 1.0]),
        ("等权", [0.5, 0.5]),
    ]:
        m = pd.DataFrame([weights] * len(days), index=days)
        shocks[label] = attribution(levels, m)
        ret = levels[500].official * weights[0] + levels[1000].official * weights[1]
        paths[label] = {label: (ret, long, long)}
    summarize(paths, shocks, levels[500].event, dest)
    tracking = []
    for n in [500, 1000]:
        series = levels[n]
        for label, mask in periods(days).items():
            t = series.loc[mask]
            err = t.reset - t.official
            tracking.append(
                dict(
                    index=n,
                    period=label,
                    days=len(t),
                    correlation=t.reset.corr(t.official),
                    mean_abs_bp=err.abs().mean() * 1e4,
                    peak_bp=err.abs().max() * 1e4,
                    peak_date=err.abs().idxmax(),
                    bias=ann_return(err),
                    daily_swap_bp=t.impact.abs().mean() * 1e4,
                )
            )
    pd.DataFrame(tracking).to_csv(dest / "tracking.csv", index=False)


def run(dest, frozen):
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(exist_ok=True, parents=True)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp)
        inputs, out = root / "inputs", root / "outputs"
        out.mkdir()
        inputs.mkdir()
        for sub in [
            "members.parquet",
            "actions.parquet",
            "exits.parquet",
            "manifest.json",
        ]:
            shutil.copyfile(frozen / sub, inputs / sub)
        for item in json.loads((inputs / "manifest.json").read_text())["outputs"]:
            if artifact_record(inputs / item["path"], inputs) != item:
                raise ValueError("changed frozen inputs")
        if (frozen / "extra.csv").exists():
            shutil.copyfile(frozen / "extra.csv", inputs / "extra.csv")
        else:
            extra = {
                k: pd.read_csv(
                    ROOT / f"output/recommended/{k}_longflat.csv",
                    index_col="date",
                    parse_dates=True,
                ).position
                for k in EXTRA
            }
            pd.DataFrame(extra).loc["2015-04-14":END].to_csv(inputs / "extra.csv")
        shutil.copyfile(PLAN, inputs / "plan.md")
        levels = reconstruct(inputs, out)
        evaluate(levels, out)
        workbook(out)
        chart(out)
        refs = [
            *QUARTERS,
            SPOT,
            SECTOR,
            CONTRACTS,
            FIVE,
            GRID / "grid.csv",
            *sorted((GRID / "daily").glob("*.parquet")),
        ]
        code = [
            ROOT / f"backtest/{n}.py"
            for n in (
                "index_rebalance",
                "index_rebalance_inputs",
                "index_rebalance_study",
                "index_rebalance_report",
                "industry_cycle",
                "intraday_flow_pilot",
                "metrics",
                "run_manifest",
            )
        ]
        write_manifest(
            root,
            dict(
                status="complete",
                start=START,
                through=END,
                sources=[artifact_record(p, ROOT) for p in refs + code],
                inputs=[artifact_record(p, root) for p in sorted(inputs.iterdir())],
                outputs=[artifact_record(p, root) for p in sorted(out.iterdir())],
            ),
        )
        root.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    opts = parser.parse_args()
    run(opts.output, opts.inputs)
