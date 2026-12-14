"""成对比较已确定的期货信号在 T 收盘、T+1 开盘、T+1 收盘成交的差异。"""
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl.utils import get_column_letter

from backtest.data import _expiry_from_symbol
from backtest.execution_ledger import contract_ledger, futures_weights
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff


OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
CH, SW, INC = "固定行业挑战者", "原20%牛熊切换", "固定现役期货"
SAME, OPEN, CLOSE = "信号日收盘", "次日开盘", "次日收盘"


def main():
    futures = pd.read_csv(RUNS / "20261208-industry-cycle-r2/inputs/contracts.csv.gz", parse_dates=["date"])
    op = pd.read_parquet(OUT / "合约开盘价.parquet")
    futures = futures.set_index(["date", "symbol"])
    pd.testing.assert_index_equal(futures.index, op.index)
    futures = futures.join(op).reset_index()
    calendar = pd.DatetimeIndex(futures.date.unique(), name="date")
    assert len(calendar) == 2832 and calendar.is_monotonic_increasing and futures.open.gt(0).all()
    first_im = futures.loc[futures.symbol.str.startswith("IM"), "date"].min()
    weights = futures_weights(calendar, first_im)
    expiry = {}
    for symbol in futures.symbol.unique():
        nominal = pd.Timestamp(_expiry_from_symbol(symbol))
        loc = calendar.searchsorted(nominal)
        expiry[symbol] = calendar[loc] if loc < len(calendar) else nominal

    base = pd.read_parquet(RUNS / "20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet")
    old = pd.read_excel(RUNS / "20261211-bull-bear-direction/20%牛熊方向约束_自IC上市.xlsx",
                        sheet_name="逐日仓位与收益", index_col="交易日")
    assert old.index.equals(calendar)
    signals = pd.DataFrame({CH: base["side"]["252_8_stable"].reindex(calendar).fillna(0),
                            SW: old["原20%切换｜收盘目标"], INC: old["固定现役期货｜收盘目标"]})
    assert signals.isin([-1, 0, 1]).all().all()
    historical = {CH: base["net"]["252_8_stable"].loc[calendar],
                  SW: old["原20%切换｜净日收益"], INC: old["固定现役期货｜净日收益"]}
    results, metrics, intervals, events = {}, [], [], []
    periods = {"IC上市以来": ("2015-04-16", "2026-12-08"), "原2016年以来": ("2016-01-04", "2026-12-08"),
               "2015年至2023年底": ("2015-04-16", "2023-12-29"), "2024年以来": ("2024-01-02", "2026-12-08")}
    for name, signal in signals.items():
        for timing, price in [(SAME, "close"), (OPEN, "open"), (CLOSE, "close")]:
            # contract_ledger reads yesterday's array element for a fill. Align that element
            # to today's observed close signal only in the explicitly hypothetical same-close variant.
            input_signal = signal.shift(-1, fill_value=0) if timing == SAME else signal
            book = contract_ledger(futures, input_signal, weights, fill=price, cost_bps=3.0, expiries=expiry)
            expected = signal.copy() if timing == SAME else signal.shift(1, fill_value=0)
            expected.iloc[0] = 0  # no prior open interest on IC's listing day
            np.testing.assert_array_equal(book.decision_signal, expected)
            if timing == CLOSE:
                np.testing.assert_allclose(book.ret, historical[name], atol=1e-12, rtol=0)
            np.testing.assert_allclose((1 + book.ret).cumprod(), book.equity, rtol=1e-12)
            np.testing.assert_allclose(book.gross_pnl - book.cost,
                                       book.equity.diff().fillna(book.equity.iloc[0] - 1), atol=1e-12)
            results[name, timing] = book.ret
            for win, (start, end) in periods.items():
                r = book.ret.loc[start:end]
                metrics.append([name, timing, win, len(r), ann_return(r), sharpe(r), max_drawdown(r),
                                (1+r).prod(), ann_return(book.cost_return.loc[r.index])])
            if name == CH:
                for dt in pd.to_datetime(["2024-02-02", "2026-11-23"]):
                    start = calendar.get_loc(dt)
                    for lag, day in enumerate(calendar[start:start+3]):
                        events.append([dt, lag, day, timing, signal.loc[day], book.decision_signal.loc[day],
                                       book.ret.loc[day], book.symbols.loc[day]])
        for win, (start, end) in periods.items():
            paired = paired_block_bootstrap_sharpe_diff(results[name, OPEN].loc[start:end],
                                                         results[name, CLOSE].loc[start:end],
                                                         block=20, n=4000, seed=1211)
            intervals.append([name, win, paired["diff_sharpe"], paired["ci_lo"], paired["ci_hi"]])
        print("完成", name, flush=True)

    ret = pd.DataFrame(results)
    metrics = pd.DataFrame(metrics, columns=["策略","成交","窗口","交易日","算术年化净收益","夏普","最大回撤","期末净值","年化成本"])
    boot = pd.DataFrame(intervals, columns=["策略","窗口","开盘减收盘夏普","95%下界","95%上界"])
    events = pd.DataFrame(events, columns=["信号日","第几个交易日","日期","成交","当日收盘信号","成交后的方向","当日净收益","成交后合约"])
    month = (1 + ret).groupby(ret.index.to_period("M")).prod() - 1
    year = (1 + ret).groupby(ret.index.year).prod() - 1
    np.testing.assert_allclose((1+month).groupby(month.index.year).prod()-1, year, atol=1e-12)
    for m in ["2024-02", "2026-11"]:
        for t in [SAME, OPEN, CLOSE]:
            np.testing.assert_allclose(month.loc[m, (CH,t)], month.loc[m, (SW,t)], atol=1e-12)
    notes = pd.DataFrame([
        ("研究对象", "中信一级252日领涨8对低波8，纯挑战者缺信号时空仓。20%切换为牛用现役、熊用挑战者，行业信号缺失时回到现役。"),
        ("成交", "同收盘使用最终T日收盘信号并假设能以同一收盘价成交，仅作时点敏感性分析。其余两组均用前一交易日收盘信号。各组都用前一交易日持仓量择约。"),
        ("记账", "按实际合约逐日盯市至收盘，原仓承担前收至成交价的盈亏，成交后新仓承担成交价至收盘的盈亏。次日收盘新仓从再下一交易日开始承担价格变动。"),
        ("假设", "按当前权益调整名义头寸。IC先单合约，IM有前日持仓量后两品种各半。单边成本3个基点，含换月；未模拟盘口冲击和涨跌停排队。各账户首日因缺少前日持仓量都从空仓开始。"),
        ("统计", "算术年化为平均日净收益乘245。各时间窗含空仓日，月度及年度按日净收益复利。配对区间采用20日块、4000次重抽样。"),
    ], columns=["项目","口径"])
    with pd.ExcelWriter(OUT / "期货挑战者三种成交时点.xlsx", engine="openpyxl") as writer:
        for sheet, frame in [("分窗绩效", metrics), ("开盘对收盘", boot), ("年度净收益", year),
                             ("月度净收益", month), ("两次翻多", events), ("逐日净收益", ret), ("口径", notes)]:
            if isinstance(frame.columns, pd.MultiIndex):
                frame = frame.copy()
                frame.columns = [a+"｜"+b for a,b in frame.columns]
                if isinstance(frame.index, pd.PeriodIndex):
                    frame.index = frame.index.astype(str)
                frame = frame.rename_axis({"年度净收益":"年度","月度净收益":"月份","逐日净收益":"日期"}[sheet]).reset_index()
            frame.to_excel(writer, sheet_name=sheet, index=False)
            ws = writer.sheets[sheet]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for i, c in enumerate(frame.columns, 1):
                letter = get_column_letter(i)
                ws.column_dimensions[letter].width = 120 if c == "口径" else max(18, 2*len(c)+3)
                if c in ("算术年化净收益","最大回撤","年化成本","当日净收益") or "｜" in c:
                    fmt = "0.00%"
                elif c in ("日期","信号日"):
                    fmt = "yyyy-mm-dd"
                elif pd.api.types.is_float_dtype(frame[c]):
                    fmt = "0.0000"
                else:
                    continue
                for cell in ws[letter][1:]:
                    cell.number_format = fmt
    print(metrics.round(4).to_string(index=False))
    print(month.loc[["2024-02","2026-11"]].round(6).to_string())
    print(boot.round(4).to_string(index=False))
    print(events.round(5).to_string(index=False))


if __name__ == "__main__":
    main()
