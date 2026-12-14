"""Summarize the parameter grid and assess pre-2024 choices on the late window."""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from backtest.industry_cycle_inputs import ROOT, SPOT
from backtest.industry_cycle import market_forward
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff
from backtest.run_manifest import artifact_record, write_manifest


def heatmap(grid, path):
    common = grid[grid.window.eq("all_family_common") & grid.n.notna()]
    rows = sorted(set(zip(common.family, common.lookback.astype(int))))
    cols = sorted(common.n.unique().astype(int))
    fig, axs = plt.subplots(1, 4, figsize=(11, 6.6), sharey=True, layout="constrained")
    limit = common.delta_sharpe.abs().max()
    cmap = plt.get_cmap("RdBu").copy()
    cmap.set_bad("#e7e7e7")
    for ax, (pool, leg) in zip(axs, [(p, l) for p in ("spot", "futures") for l in ("stable", "bottom")]):
        values = common[common.pool.eq(pool) & common.comparator.eq(leg)].pivot(
            index=["family", "lookback"], columns="n", values="delta_sharpe").reindex(index=rows, columns=cols)
        im = ax.imshow(values, aspect="auto", cmap=cmap, vmin=-limit, vmax=limit)
        ax.set_xticks(range(len(cols)), cols)
        ax.set_yticks(range(len(rows)), [f"{f.replace('_', ' ')}   {l}d" for f, l in rows], fontsize=8)
        ax.set_xlabel("Industries per basket")
        ax.set_title(f"{pool.title()} / {leg}", fontsize=11)
        for i in range(3, len(rows), 3):
            ax.axhline(i-.5, color="white", lw=2)
    fig.suptitle(f"Sharpe difference vs incumbent on common dates\n{common.start.iloc[0]} to {common.end.iloc[0]}")
    fig.colorbar(im, ax=axs, shrink=.84, label="Industry rule minus incumbent")
    fig.savefig(path, dpi=170)
    plt.close(fig)


def run(parent, output):
    output.mkdir(parents=True, exist_ok=False)
    grid = pd.read_csv(parent / "outputs/grid.csv")
    fixed = pd.read_csv(parent / "outputs/fixed_comparisons.csv")
    px = pd.read_csv(parent / "inputs/closes.csv.gz", index_col="date", parse_dates=True)
    market = px[SPOT].pct_change(fill_method=None).mean(axis=1, skipna=False)
    tally = grid[grid.n.notna()].groupby(["pool", "family", "window", "comparator"]).agg(
        start=("start", "first"), end=("end", "first"), configurations=("rule", "size"),
        beat_base=("delta_sharpe", lambda x: x.gt(0).sum()), median_delta=("delta_sharpe", "median"),
        median_annual_gap=("delta_annual_net", "median"), median_next20_gap=("next20_gap", "median"))
    tally.to_csv(output / "parameter_summary.csv")
    inference, states = [], []
    for pool in ("spot", "futures"):
        net = pd.read_csv(parent / f"outputs/{pool}_net.csv.gz", index_col="date", parse_dates=True)
        side = pd.read_csv(parent / f"outputs/{pool}_side.csv.gz", index_col="date", parse_dates=True)
        for row in fixed[fixed.pool.eq(pool) & fixed.window.eq("late")].itertuples():
            days = net.loc[row.start:row.end].index
            r = net.loc[days, row.rule]
            b = net.loc[days, "incumbent"]
            test = paired_block_bootstrap_sharpe_diff(r, b, block=20, n=4000, seed=1208)
            np.testing.assert_allclose(test["diff_sharpe"], row.delta_sharpe, atol=1e-9)
            inference.append(dict(pool=pool, rule=row.rule, selection=row.selection, **test))
            for horizon in (1, 5, 20):
                future = market_forward(market.loc[:row.end], horizon).loc[days]
                data = pd.DataFrame(dict(fwd=future, incumbent=side.loc[days, "incumbent"].gt(0),
                                         industry=side.loc[days, row.rule].gt(0))).dropna()
                for (inc, ind), sub in data.groupby(["incumbent", "industry"]):
                    states.append(dict(pool=pool, rule=row.rule, selection=row.selection, days=horizon,
                                       incumbent_up=inc, industry_up=ind, n=len(sub),
                                       mean_market=sub.fwd.mean(), market_win=sub.fwd.gt(0).mean()))
    pd.DataFrame(inference).to_csv(output / "paired_intervals.csv", index=False)
    pd.DataFrame(states).to_csv(output / "conditional_market.csv", index=False)
    heatmap(grid, output / "common_window_grid.png")
    write_manifest(output, dict(status="complete", parent=artifact_record(parent / "manifest.json", ROOT),
                                code=[artifact_record(Path(__file__).resolve(), ROOT),
                                      artifact_record(ROOT / "backtest/paired_bootstrap.py", ROOT)],
                                outputs=[artifact_record(p, output) for p in sorted(output.iterdir())]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.run.resolve(), args.output)
