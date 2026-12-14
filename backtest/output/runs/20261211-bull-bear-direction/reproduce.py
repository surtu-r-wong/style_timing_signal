"""20% 中证全指牛熊下的 IC/IM 方向约束回测。"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl.utils import get_column_letter

from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, max_drawdown, sharpe


OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
END = "2026-12-08"
BASE = "原20%切换"
INC = "固定现役期货"
windows = {
    "全期": ("2016-01-04", END),
    "2016–2020": ("2016-01-04", "2020-12-31"),
    "2021–2023": ("2021-01-04", "2023-12-29"),
    "2024年以来": ("2024-01-02", END),
}


def confirmed_regime(close):
    """1 为牛，0 为熊。保留样本开始前已经确认的状态。"""
    peak = trough = close.iloc[0]
    regime = np.nan
    history = []
    for price in close:
        if regime != 0:
            peak = max(peak, price)
        if regime != 1:
            trough = min(trough, price)
        if regime != 0 and price <= 0.8 * peak:
            regime, trough = 0, price
        elif regime != 1 and price >= 1.2 * trough:
            regime, peak = 1, price
        history.append(regime)
    return pd.Series(history, index=close.index)


def main(from_listing=False):
    prior = pd.read_parquet(RUNS / "20261211-bull-bear-futures/主指数逐日.parquet")
    close = pd.read_parquet(RUNS / "20261210-breadth-index-quadrants/index_closes.parquet")["000985.CSI"]
    sides = pd.read_parquet(RUNS / "20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet")["side"]
    incumbent, challenger = sides["incumbent"], sides["252_8_stable"]
    regime = confirmed_regime(close).reindex(sides.index)
    assert prior.index[0] == pd.Timestamp("2016-01-04") and prior.index[-1] == pd.Timestamp(END)
    np.testing.assert_array_equal(regime.loc[prior.index], prior["牛熊状态"]["20%反转"])
    bull, bear = regime.eq(1), regime.eq(0)
    routed = incumbent.where(~(bear & incumbent.notna() & challenger.notna()), challenger)
    targets = {BASE: routed, INC: incumbent}
    for bull_name, bull_side in [
        ("牛按信号做多", routed.clip(lower=0)),
        ("牛持续做多", pd.Series(1.0, index=sides.index)),
    ]:
        for bear_name, bear_side in [
            ("熊按信号做空", routed.clip(upper=0)),
            ("熊全程空仓", pd.Series(0.0, index=sides.index)),
            ("熊持续做空", pd.Series(-1.0, index=sides.index)),
        ]:
            target = bull_side.where(bull, 0.0) + bear_side.where(bear, 0.0)
            assert not target.loc[bull].lt(0).any() and not target.loc[bear].gt(0).any()
            targets[f"{bull_name}，{bear_name}"] = target
    quotes = pd.read_csv(RUNS / "20261208-industry-cycle-r2/inputs/contracts.csv.gz", parse_dates=["date"])
    market = futures_market(quotes, sides.index)
    dates = market["index"] if from_listing else prior.index
    assert regime.loc[dates].notna().all() and dates[-1] == pd.Timestamp(END)
    targets = pd.DataFrame(targets).reindex(market["index"]).fillna(0)
    assert targets.isin([-1.0, 0.0, 1.0]).all().all()
    books = batch_close_ledgers(market, targets, cost_bps=3.0)
    net = pd.DataFrame({name: book.ret for name, book in books.items()}).loc[dates]
    held = pd.DataFrame({name: book.decision_signal.shift(1, fill_value=0) for name, book in books.items()}).loc[dates]
    for k, original in [(BASE, "20%反转 牛用现役·熊用挑战者"), (INC, "固定现役")]:
        np.testing.assert_allclose(net.loc[prior.index, k], prior["净日收益"][original], atol=1e-12, rtol=0)
    assert net.notna().all().all() and held.notna().all().all()
    periods = windows.copy()
    workbook = OUT / "20%牛熊方向约束期货回测.xlsx"
    if from_listing:
        extra = dates[dates < prior.index[0]]
        assert dates[0] == pd.Timestamp("2015-04-16") and len(extra) == 177
        assert sides.loc[extra, ["incumbent", "252_8_stable"]].notna().all().all()
        original_net = pd.read_excel(workbook, sheet_name="逐日仓位与收益", index_col=0)
        pd.testing.assert_index_equal(original_net.index, prior.index, check_names=False)
        np.testing.assert_allclose(net.loc[prior.index], original_net[net.add_suffix("｜净日收益").columns],
                                   atol=1e-12, rtol=0)
        periods = {"上市以来": (dates[0], END), "新增2015段": (extra[0], extra[-1]),
                   "2016年以来": windows["全期"], **{k: v for k, v in windows.items() if k != "全期"}}
        workbook = OUT / "20%牛熊方向约束_自IC上市.xlsx"
    summary = []
    for window, (start, end) in periods.items():
        for name, r in net.loc[start:end].items():
            pos = held.loc[r.index, name]
            summary.append([window, name, len(r), ann_return(r), sharpe(r), max_drawdown(r),
                            (1 + r).prod(), pos.eq(1).mean(), pos.eq(-1).mean(), pos.eq(0).mean()])
    metrics = pd.DataFrame(summary, columns=["窗口", "策略", "交易日", "算术年化净收益", "夏普",
                                            "最大回撤", "期末净值", "持多占比", "持空占比", "空仓占比"])
    annual = (1 + net).groupby(dates.year).prod() - 1
    annual.index.name = "年度"
    np.testing.assert_allclose((1 + annual).prod(), (1 + net).prod(), rtol=1e-12)
    daily = pd.concat([regime.loc[dates].rename("决策日牛熊（1牛0熊）"),
                       targets.loc[dates].add_suffix("｜收盘目标"), net.add_suffix("｜净日收益")], axis=1)
    notes = pd.DataFrame([
        ("牛熊", "中证全指自本段高点收盘跌20%转熊，自本段低点收盘涨20%转牛；确认前保持原状态。"),
        ("原20%切换", "牛用现役，熊用中信一级252日领涨8对低波8，行业信号缺失时回到现役。两种信号都可以做多或做空。"),
        ("按信号", "牛市仅保留原切换信号多仓，熊市仅保留原切换信号空头，反方向或无仓位时持现金。"),
        ("持续做多或做空", "整个已确认的牛市或熊市维持指定方向；熊全程空仓时仓位固定为零。"),
        ("期货执行", "T收盘确定目标，T+1收盘交易，T+2收盘取得首段盈亏。IC/IM按原权重与换月，单边成本3个基点。空仓现金收益按0计。"),
        ("绩效", "所有交易日均计入；算术年化净收益为日均净收益×245，年度收益及期末净值按日复利，最大回撤含期初本金。各窗口净值均从1起算。"),
        ("占比", "持多、持空、空仓占比按各日收盘前承担当段盈亏的实际方向统计。"),
        ("日期", f"{dates[0].date()}至{END}，首尾年度以实际交易日期为准。"),
    ], columns=["项目", "口径"])
    with pd.ExcelWriter(workbook, engine="openpyxl") as writer:
        for sheet, frame in [("分期绩效", metrics), ("年度净收益", annual.reset_index()), ("执行口径", notes),
                             ("逐日仓位与收益", daily.rename_axis("交易日").reset_index())]:
            frame.to_excel(writer, sheet_name=sheet, index=False)
            ws = writer.sheets[sheet]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for i, col in enumerate(frame.columns, start=1):
                width = max(17, 2 * len(col) + 3)
                if col == "策略":
                    width = 38
                elif col == "口径":
                    width = 110
                ws.column_dimensions[get_column_letter(i)].width = width
                fmt = None
                if (sheet == "年度净收益" and i > 1) or col in ["算术年化净收益", "最大回撤", "持多占比", "持空占比", "空仓占比"]:
                    fmt = "0.00%"
                elif col in ["夏普", "期末净值"]:
                    fmt = "0.00"
                if fmt:
                    for cell in ws[get_column_letter(i)][1:]:
                        cell.number_format = fmt
    print(metrics.to_string(index=False, float_format=lambda v: f"{v:.4f}"))
    print(annual.round(4).to_string())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-listing", action="store_true", help="自IC上市计算，保留原2016年对照")
    main(parser.parse_args().from_listing)
