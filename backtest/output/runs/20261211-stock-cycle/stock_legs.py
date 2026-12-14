"""月末选两组股票，分桶与同候选集、同数量直接排名配对。"""
from pathlib import Path
import numpy as np
import pandas as pd

from signals.equal_weight.generate_signal import calculate_contrast_equal_weight_signal

OUT = Path(__file__).resolve().parent
INPUT = OUT / "inputs"
GLOBAL = [8, 10, 20, 30, 50, 100, 200]
SIZES = {"市值五桶": [2, 4, 6, 10, 20, 40], "国证一级": [1, 2, 3, 5, 10, 20]}


def build():
    cap = pd.read_parquet(INPUT / "月末流通市值.parquet")
    cni = pd.read_parquet(INPUT / "国证一级历史名单.parquet")
    snapshots = {d: g.set_index("stock_code").l1 for d, g in cni.groupby("usable", sort=True)}
    assert all(g.index.is_unique and g.notna().all() for g in snapshots.values())
    stamps = pd.DatetimeIndex(snapshots)
    metadata, legs, rosters, audits = {}, {}, [], []
    history = pd.DataFrame()
    for path in sorted(INPUT.glob("收益*.parquet")):
        quarter = pd.read_parquet(path)
        data = pd.concat([history, quarter]).sort_index(axis=1)
        for month, month_days in quarter.index.to_series().groupby(quarter.index.to_period("M")):
            start = data.index.get_loc(month_days.iloc[0])
            if start < 253:
                continue
            ranking = data.index[start-1]
            assert ranking.to_period("M") < month
            trailing = data.iloc[start-252:start]
            eligible = (data.iloc[start-253].notna() & trailing.iloc[-1].notna() & trailing.count().ge(240))
            trailing = trailing.loc[:,eligible]
            assert trailing.shape[1] > max(GLOBAL)
            rank = pd.DataFrame({"top": np.log1p(trailing).sum(), "stable": trailing.std()})
            top_order = rank["top"].sort_values(ascending=False,kind="stable").index
            low_order = rank["stable"].sort_values(kind="stable").index
            raw = data.loc[month_days]

            def record(key, family, n, cmp, pool, groups, top, low):
                assert len(top) == len(low) and len(top) > 0 and len(set(top)) == len(top) and len(set(low)) == len(low)
                assert set(top).union(low) <= set(rank.index)
                a, b = raw[top], raw[low]
                basket = pd.DataFrame({"top": a.fillna(0).mean(axis=1), "stable": b.fillna(0).mean(axis=1)})
                legs.setdefault(key,[]).append(basket)
                metadata[key] = (family, n, cmp)
                rosters.append((key, str(month), ranking, "|".join(top), "|".join(low)))
                audits.append((key,str(month),len(pool),groups,len(top),len(set(top)&set(low)),
                               a.isna().to_numpy().mean(),b.isna().to_numpy().mean(),
                               float(a.max().max()), float(b.max().max())))

            for n in GLOBAL:
                record(f"全市场-{n}", "全市场", n, False, rank, 1, top_order[:n].tolist(), low_order[:n].tolist())
            for family, sizes in SIZES.items():
                if family == "市值五桶":
                    if ranking not in cap.index:
                        continue
                    size = cap.loc[ranking].reindex(rank.index).dropna().sort_values(kind="stable")
                    if len(size) < 0.8 * len(rank):
                        raise ValueError(f"市值覆盖异常 {ranking} {len(size)}/{len(rank)}")
                    labels = pd.Series(np.arange(len(size))*5//len(size),index=size.index)
                else:
                    stamp = stamps[stamps <= ranking][-1]
                    labels = pd.Series(rank.index.str[:6].map(snapshots[stamp]),index=rank.index).dropna()
                grouped = [set(g.index) for _, g in labels.groupby(labels,sort=True)]
                tops = [top_order[top_order.isin(g)].to_list() for g in grouped]
                lows = [low_order[low_order.isin(g)].to_list() for g in grouped]
                for n in sizes:
                    valid = [i for i,g in enumerate(grouped) if len(g) >= 2*n]
                    pool = set.union(*(grouped[i] for i in valid))
                    k = n*len(valid)
                    tag = f"{family}-{n}"
                    record(tag, family, n, False, pool, len(valid),
                           [c for i in valid for c in tops[i][:n]], [c for i in valid for c in lows[i][:n]])
                    record(tag+"对照", family, n, True, pool, len(valid),
                           top_order[top_order.isin(pool)][:k].tolist(), low_order[low_order.isin(pool)][:k].tolist())
        history = data.tail(253).copy()
    calendar = pd.DatetimeIndex(pd.read_csv(OUT.parent/"20261208-industry-cycle-r2/inputs/incumbents.csv",
                                            usecols=["date"],parse_dates=["date"]).date)
    scores = {}
    for key, portions in legs.items():
        frame = pd.concat(portions)
        assert frame.index.equals(calendar[calendar >= frame.index[0]]) and frame.notna().all().all()
        s = calculate_contrast_equal_weight_signal((1+frame).cumprod(), 20, 40, 5).factor_value
        scores[key] = s.iloc[138:].round(4)
    scores = pd.DataFrame(scores)
    assert scores.loc["2016":].notna().all().all() and len(scores.columns) == 31
    scores.to_parquet(OUT/"个股因子.parquet")
    pd.DataFrame.from_dict(metadata,orient="index",columns=["选股方式","N","同池直接选对照"]).rename_axis("规则").to_csv(OUT/"规则.csv")
    pd.DataFrame(rosters,columns=["规则","持有月","排名日","领涨股","低波股"]).to_parquet(OUT/"逐月名单.parquet",index=False)
    pd.DataFrame(audits,columns=["规则","持有月","候选股","桶数","每边股数","重合数","领涨缺价占比",
                               "低波缺价占比","领涨最大单股日涨幅","低波最大单股日涨幅"]).to_parquet(OUT/"覆盖核查.parquet",index=False)
    print("verified",scores.shape,scores.apply(lambda s:s.first_valid_index()).unique(),flush=True)

if __name__ == "__main__":
    build()
