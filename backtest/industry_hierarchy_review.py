"""Check the frozen grid, compare the six native levels and evaluate choices made on early windows."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.industry_cycle import market_forward
from backtest.industry_cycle_inputs import ROOT, SPOT
from backtest.industry_cycle_review import heatmap
from backtest.industry_hierarchy_inputs import BASELINE
from backtest.paired_bootstrap import moving_block_indices, paired_block_bootstrap_sharpe_diff
from backtest.run_manifest import artifact_record, write_manifest


def review(run, output, baseline=BASELINE):
    grid = pd.read_csv(run/"grid.csv")
    native = grid[grid.family.str.fullmatch(r"CITIC_L[123]|SW_L[123]")]
    late = native[native.window.eq("late")].copy()
    if len(late)!=360 or set(late.sessions)!={710} or len(late[["start","end"]].drop_duplicates())!=1:
        raise ValueError("core windows or parameter grid differ")
    previous = pd.read_csv(baseline.parent/"outputs/grid.csv")
    controls = previous[previous.window.eq("late") & previous.n.notna()
                        & previous.family.isin(["CSI_L2","CSI_L3","WIND_8"])].copy()
    controls["rule"] = (controls.lookback.astype(int).astype(str)+"_"+controls.n.astype(int).astype(str)
                        +"_"+controls.comparator)
    both = controls.merge(grid, on=["pool","family","rule","window","start","end"], validate="one_to_one")
    if len(both)!=len(controls): raise ValueError("missing baseline controls")
    for metric in ("sharpe","annual_net","max_dd","next20_gap"):
        np.testing.assert_allclose(both[metric+"_x"], both[metric+"_y"], atol=1e-9, equal_nan=True)
    market = pd.read_csv(baseline/"closes.csv.gz",usecols=["date",*SPOT],index_col="date",parse_dates=True)
    forwards = {h:market_forward(market.pct_change(fill_method=None).mean(axis=1,skipna=False),h)
                for h in (1,5,20)}
    outrows, states, market_intervals = [], [], []
    if output.exists(): raise FileExistsError(output)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as t:
        dest=Path(t)/"review"
        dest.mkdir()
        for pool, sub in native.groupby("pool"):
            early = sub.loc[sub.window.isin(["train","validation"])].pivot(
                index=["family","rule"],columns="window",values="delta_sharpe").dropna()
            winner = early.min(axis=1).sort_values(ascending=False,kind="stable").index[0]
            tests = [(winner[0],winner[1],"early_selected")]
            tests.extend((f,"126_3_stable","fixed") for f in sorted(sub.family.unique()))
            for family,rule,selection in tests:
                row = late[(late.pool==pool)&(late.family==family)&(late.rule==rule)].iloc[0]
                daily=pd.read_parquet(run/"daily"/f"{pool}-{family}.parquet").loc[row.start:row.end]
                intervals=paired_block_bootstrap_sharpe_diff(daily["net"][rule],daily["net"]["incumbent"],
                                                             block=20,n=4000,seed=1209)
                np.testing.assert_allclose(intervals["diff_sharpe"],row.delta_sharpe,atol=1e-9)
                outrows.append(dict(pool=pool,family=family,rule=rule,selection=selection,
                                    train_delta=early.loc[(family,rule),"train"],
                                    validation_delta=early.loc[(family,rule),"validation"],
                                    late_sharpe=row.sharpe,late_incumbent=row.incumbent_sharpe,
                                    late_next20_strong=row.next20_up,late_next20_weak=row.next20_down,**intervals))
                side = daily["side"][[rule,"incumbent"]].dropna().gt(0)
                for horizon,forward in forwards.items():
                    cases=side.join(forward.rename("future"),how="left").dropna()
                    if horizon==20:
                        # Resample dates jointly to retain the dependence of overlapping 20-day returns.
                        rng=np.random.default_rng(1209)
                        values=cases.future.to_numpy()
                        strong=cases[rule].to_numpy()
                        draws=[]
                        for _ in range(8):
                            ids=moving_block_indices(len(cases),60,500,rng)
                            up=strong[ids]
                            observed=values[ids]
                            u=up.sum(axis=1)
                            d=(~up).sum(axis=1)
                            keep=(u>0)&(d>0)
                            draws.extend(((observed*up).sum(axis=1)[keep]/u[keep]
                                         -(observed*~up).sum(axis=1)[keep]/d[keep]).tolist())
                        lower,upper=np.quantile(draws,[.025,.975])
                        market_intervals.append(dict(pool=pool,family=family,rule=rule,selection=selection,
                                                     gap=values[strong].mean()-values[~strong].mean(),
                                                     ci_lo=lower,ci_hi=upper,block=60,draws=len(draws)))
                    for (strong,base),xs in cases.groupby([rule,"incumbent"]):
                        states.append(dict(pool=pool,family=family,rule=rule,selection=selection,horizon=horizon,
                                           industry_strong=strong,incumbent_strong=base,observations=len(xs),
                                           mean_forward=xs.future.mean(),positive_share=xs.future.gt(0).mean()))
        pd.DataFrame(outrows).to_csv(dest/"fixed_and_early.csv",index=False)
        pd.DataFrame(states).to_csv(dest/"conditional_market.csv",index=False)
        pd.DataFrame(market_intervals).to_csv(dest/"forward_gap_intervals.csv",index=False)
        for name,keys in (("comparator",[]),("lookback",["lookback"]),("n",["n"]),("level",["family"])):
            late.groupby(["pool","comparator",*keys]).agg(
                configurations=("rule","size"),beat=("delta_sharpe",lambda x:x.gt(0).sum()),
                median_delta=("delta_sharpe","median"),median_next20_gap=("next20_gap","median"),
                min_signal_days=("signal_days","min")).to_csv(dest/f"core_by_{name}.csv")
        heatmap(late.assign(window="all_family_common"),dest/"core_grid.png")
        write_manifest(dest,dict(run=artifact_record(run/"manifest.json",run),baseline_controls=len(both),
                                 code=artifact_record(Path(__file__).resolve(),ROOT),
                                 files=[artifact_record(f,dest) for f in sorted(dest.iterdir())]))
        dest.rename(output)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    review(args.run,args.output)
