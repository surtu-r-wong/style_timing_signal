"""Rank CITIC L1 at month-end and measure next month's equity-basket protection."""
from pathlib import Path
import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
LENGTH, N = 252, 8


def main():
    inputs = RUNS / "20261210-breadth-index-quadrants"
    market = pd.read_parquet(inputs / "index_closes.parquet")["000985.CSI"].pct_change(fill_method=None)
    counts = pd.read_parquet(inputs / "stock_breadth.parquet")
    falling = counts["端点1_下跌"] / counts["端点1_可比"]
    cutoff = market.shift(1).rolling(LENGTH).quantile(0.10)
    stress = market.lt(0) & market.le(cutoff) & falling.gt(0.70)
    old = pd.read_parquet(RUNS / "20261209-industry-hierarchy-backtest/rosters/CITIC_L1.parquet")
    old = old.query("lookback == 252 and n == 8").set_index("first_return")
    methods = ["价格低波", "低下行贝塔", "压力日平均超额", "压力日超额胜率"]
    months = []
    for edition in ["2013", "2020"]:
        ret = pd.read_parquet(RUNS / f"20261209-industry-hierarchy-returns/CITIC_L1-{edition}.parquet").sort_index(axis=1)
        for month, days in ret.index.to_series().groupby(ret.index.to_period("M")):
            j = ret.index.get_loc(days.iloc[0])
            if j < LENGTH or not "2016-01" <= str(month) <= "2026-11" or days.iloc[0] not in old.index:
                continue
            history = ret.iloc[j-LENGTH:j].dropna(axis=1)
            benchmark = market.reindex(history.index)
            hit = stress.reindex(history.index, fill_value=False)
            if benchmark.isna().any() or hit.sum() < 12:
                continue
            below = benchmark.lt(0)
            down_beta = history.loc[below].apply(lambda s: s.cov(benchmark[below])) / benchmark[below].var()
            excess = history.loc[hit].sub(benchmark.loc[hit], axis=0)
            selections = [history.std().nsmallest(N).index, down_beta.nsmallest(N).index,
                          excess.mean().nlargest(N).index,
                          pd.DataFrame({"win":excess.gt(0).mean(), "mean":excess.mean()})
                          .sort_values(["win", "mean"], ascending=False, kind="stable").head(N).index]
            assert set(selections[0]) == set(old.loc[days.iloc[0], "stable"].split("|"))
            obs = pd.DataFrame({label:ret.loc[days,group].mean(axis=1,skipna=False)
                                for label,group in zip(methods,selections)})
            obs["中证全指"], obs["市场压力日"] = market.loc[days], stress.loc[days]
            assert obs.notna().all().all() and history.index[-1] < days.iloc[0]
            months.append(obs)
    daily = pd.concat(months)
    summary = []
    for name, frame in [("2016年以来", daily), ("2024年以来", daily.loc["2024":])]:
        for condition, subset in [("压力日", frame[frame["市场压力日"]]), ("市场下跌日", frame[frame["中证全指"] < 0])]:
            for method in methods:
                extra = subset[method] - subset["中证全指"]
                summary.append([name,frame.index.to_period("M").nunique(),condition,len(subset),method,
                                subset["中证全指"].mean(),subset[method].mean(),extra.mean(),extra.gt(0).mean()])
    result = pd.DataFrame(summary,columns=["区间","可比较月数","市场条件","观测日数","防守选法","指数日均收益",
                                          "篮子日均收益","相对指数日均超额","跑赢指数日占比"])
    result.to_csv(OUT / "次月防守表现.csv",index=False,encoding="utf-8-sig")
    print(result[result["市场条件"] == "压力日"].round(5).to_string(index=False))


if __name__ == "__main__":
    main()
