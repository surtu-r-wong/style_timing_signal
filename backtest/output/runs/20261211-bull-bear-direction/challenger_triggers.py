"""Rebuild the two observed long signals from frozen industry returns."""
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl.utils import get_column_letter

from backtest.industry_hierarchy_cycle import baskets
from signals.equal_weight.generate_signal import STD_FLOOR, calculate_contrast_equal_weight_signal


OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
TRIGGERS = pd.to_datetime(["2024-02-02", "2026-11-23"])
LEGS = ["top", "stable"]


def calculate(legs):
    nav = (1 + legs).cumprod()
    return calculate_contrast_equal_weight_signal(nav, 20, 40, 5)


def main():
    returns = pd.read_parquet(RUNS / "20261209-industry-hierarchy-returns/CITIC_L1-2020.parquet")
    basket_returns, rosters = baskets(returns, 252, [8])
    legs = basket_returns[8][LEGS].dropna()
    assert len(legs) == len(basket_returns[8].loc[legs.index[0]:])
    score = calculate(legs)
    saved = pd.read_parquet(RUNS / "20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet")["side"]
    regime = pd.read_parquet(RUNS / "20261211-bull-bear-futures/主指数逐日.parquet")["牛熊状态"]["20%反转"]
    indices = RUNS / "20261210-breadth-index-quadrants"
    close = pd.read_parquet(indices / "index_closes.parquet")["000985.CSI"]
    breadth = pd.read_parquet(indices / "stock_breadth.parquet")
    selection = RUNS / "20261210-citic-l1-selection-audit"
    names = pd.read_excel(selection / "行业名单与选法核查.xlsx", sheet_name="逐行业排名底稿",
                          usecols=["持有月", "行情代码", "行业"])
    names = names[names["持有月"] == "2024-02"].set_index("行情代码")["行业"]
    roster_by_month = {r["first_return"].to_period("M"): r for r in rosters}
    spread = legs.top - legs.stable
    relative = (1 + spread).rolling(20).apply(np.prod, raw=True) - 1
    mean40 = relative.rolling(40).mean()
    z = (relative - mean40) / relative.rolling(40).std().clip(lower=STD_FLOOR)
    daily = pd.DataFrame({
        "中证全指日收益": close.pct_change(), "中证全指20日收益": close.pct_change(20),
        "可比A股当日下跌占比": breadth["端点1_下跌"] / breadth["端点1_可比"],
        "可比A股当日上涨占比": breadth["端点1_上涨"] / breadth["端点1_可比"],
        "可比A股20日下跌占比": breadth["端点20_下跌"] / breadth["端点20_可比"],
        "领涨篮子日收益": legs.top, "低波篮子日收益": legs.stable, "当日收益差": spread,
        "移出20日窗口的收益差": spread.shift(20), "20日相对收益": relative, "相对收益40日均值": mean40,
        "标准分": z, "原始分": score.factor_value_raw, "移出5日窗口的原始分": score.factor_value_raw.shift(5),
        "5日平滑分": score.factor_value.round(4), "挑战者收盘目标": saved["252_8_stable"],
        "现役收盘目标": saved["incumbent"], "当天承担盈亏的挑战者方向": saved["252_8_stable"].shift(2),
    })
    months = TRIGGERS.to_period("M")
    daily = daily[daily.index.to_period("M").isin(months)].copy()
    assert len(daily) == 36 and regime.loc[daily.index].eq(0).all() and daily.notna().all().all()
    np.testing.assert_array_equal(np.sign(daily["5日平滑分"]), daily["挑战者收盘目标"])
    np.testing.assert_allclose(np.tanh(daily["标准分"] / 2), daily["原始分"], atol=1e-12, rtol=0)
    changes, effects, comparisons = [], [], []
    for dt, month in zip(TRIGGERS, months):
        row, prev = roster_by_month[month], roster_by_month[month - 1]
        window = legs.index[legs.index.to_period("M") == month]
        assert daily.loc[window[0], "挑战者收盘目标"] == -1
        assert list(window[daily.loc[window, "挑战者收盘目标"].diff().eq(2)]) == [dt]
        last_legs = legs.loc[:window[-1]].copy()
        for k in LEGS:
            current, past = row[k].split("|"), prev[k].split("|")
            label = "领涨组" if k == "top" else "低波组"
            changes.append([str(month), row["ranked_on"].date(), label, "、".join(names[current]),
                            "、".join(names[[c for c in current if c not in past]]),
                            "、".join(names[[c for c in past if c not in current]])])
            last_legs.loc[window, k] = returns.loc[window, past].mean(axis=1)
        alternate = calculate(last_legs).factor_value.round(4)
        daily.loc[window, "若沿用上月两组名单的分数"] = alternate.loc[window]
        top, stable = row["top"].split("|"), row["stable"].split("|")
        contributions = []
        for code in sorted(set(top + stable)):
            weight = (int(code in top) - int(code in stable)) / 8
            sector_return = returns.loc[dt, code]
            contributions.append(weight * sector_return)
            effects.append([dt, names[code], code in top, code in stable, weight, sector_return, weight * sector_return])
        np.testing.assert_allclose(sum(contributions), spread.loc[dt], atol=1e-14)
        unchanged = legs.loc[:dt].copy()
        unchanged.loc[dt, "top"] = unchanged.loc[dt, "stable"]
        comparisons.append([dt, score.factor_value.loc[dt], alternate.loc[dt], calculate(unchanged).factor_value.iloc[-1]])
    sheets = {
        "逐日信号": daily.rename_axis("交易日").reset_index(),
        "月末选定行业": pd.DataFrame(changes, columns=["持有月","排名日","篮子","名单","较上月新增","较上月移出"]),
        "翻多日行业贡献": pd.DataFrame(effects, columns=["翻多日","行业","在领涨组","在低波组","净权重","行业日收益","当日收益差贡献"]),
        "翻多日对照重算": pd.DataFrame(comparisons, columns=["翻多日","实际分数","沿用上月名单","仅将翻多日两组收益差设零"]),
    }
    with pd.ExcelWriter(OUT / "挑战者两次翻多_行业与逐日信号.xlsx", engine="openpyxl") as writer:
        for name, frame in sheets.items():
            frame.to_excel(writer, sheet_name=name, index=False)
            ws = writer.sheets[name]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for n, col in enumerate(frame, 1):
                ws.column_dimensions[get_column_letter(n)].width = 68 if col == "名单" else max(17, 2*len(col)+4)
                if any(word in col for word in ["收益", "占比", "净权重"]) and col != "仅将翻多日两组收益差设零":
                    fmt = "0.00%"
                elif col in ["交易日", "排名日", "翻多日"]:
                    fmt = "yyyy-mm-dd"
                elif pd.api.types.is_float_dtype(frame[col]):
                    fmt = "0.0000"
                else:
                    continue
                for cell in ws[get_column_letter(n)][1:]:
                    cell.number_format = fmt
    print(daily.loc[TRIGGERS].T.to_string())
    print(sheets["月末选定行业"].to_string(index=False))
    print(sheets["翻多日行业贡献"].to_string(index=False))
    print(daily["5日平滑分"].to_string())


if __name__ == "__main__":
    main()
