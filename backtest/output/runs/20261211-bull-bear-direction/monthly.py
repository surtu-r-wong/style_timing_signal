"""由已核对的净日收益复算 20% 切换与固定现役的月度收益差。"""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib import dates as mdates
from matplotlib import font_manager
from openpyxl.utils import get_column_letter


OUT = Path(__file__).resolve().parent
SOURCE = OUT / "20%牛熊方向约束_自IC上市.xlsx"
SW, INC = "原20%切换", "固定现役期货"
GAP = "当月收益差（百分点）"
RATIO = "期末相对净值（自上市）"
OLD = "期末相对净值（自2016）"


def compare():
    raw = pd.read_excel(SOURCE, sheet_name="逐日仓位与收益", index_col="交易日")
    daily = raw[[s + "｜净日收益" for s in [SW, INC]]].set_axis([SW, INC], axis=1)
    assert len(daily) == 2832 and daily.index.is_monotonic_increasing and daily.index.is_unique
    assert daily.notna().all().all() and (daily > -1).all().all()
    months = daily.index.to_period("M")
    monthly = (1 + daily).groupby(months).prod() - 1
    annual = pd.read_excel(SOURCE, sheet_name="年度净收益", index_col="年度")
    np.testing.assert_allclose((1 + monthly).groupby(monthly.index.year).prod() - 1,
                               annual[[SW, INC]], atol=1e-12, rtol=0)
    monthly[GAP] = 100 * (monthly[SW] - monthly[INC])
    factor = (1 + monthly[SW]) / (1 + monthly[INC])
    monthly["当月相对收益"] = factor - 1
    monthly[RATIO] = factor.cumprod()
    monthly[OLD] = factor.loc["2016":].cumprod()
    d_ratio = (1 + daily[SW]).cumprod() / (1 + daily[INC]).cumprod()
    np.testing.assert_allclose(monthly[RATIO], d_ratio.groupby(months).last(), atol=1e-12, rtol=0)
    monthly["净收益不同日数"] = (daily[SW] - daily[INC]).abs().gt(1e-12).groupby(months).sum()
    dates = daily.index.to_series().groupby(months)
    monthly["起日"], monthly["止日"], monthly["交易日数"] = dates.first(), dates.last(), dates.size()
    top = factor.nlargest(2).index.sort_values()
    held = raw[[s + "｜收盘目标" for s in [SW, INC]]].shift(2).fillna(0)
    held.columns = [s + "当日盈亏方向" for s in [SW, INC]]
    selected = daily.join(held).assign(日收益差百分点=100 * (daily[SW] - daily[INC]), 当日相对净值=d_ratio)
    print("去除两个跳升月后的相对净值", factor.drop(top).prod())
    print(monthly.loc[top].round(8).to_string())
    return monthly, selected.loc[months.isin(top)]


def workbook(monthly, detail):
    table = monthly.copy()
    table.index = table.index.astype(str)
    table.index.name = "月份"
    notes = pd.DataFrame([
        ("策略", "原20%切换按中证全指20%反转确认牛熊，牛用现役，熊用行业挑战者，缺行业信号回到现役。固定现役始终用现役。两者都可做多或做空。"),
        ("期间", "首月从2015年4月16日起，末月截至2026年12月8日。采用同一套IC/IM真实合约回测净日收益，含原模型的交易与换月成本。"),
        ("当月收益差", "两个账户各自由月初净值1起算，按日复利。切换减现役，以百分点表示。"),
        ("相对净值", "切换累计净值除以现役累计净值。比值大于1表示切换累计领先。工作簿同时列出自IC上市和自2016年初两个起点。"),
        ("当月相对收益", "等于（1＋切换月收益）除以（1＋现役月收益）减1。逐月连乘当月相对收益加1，可还原全期相对净值。"),
        ("逐日归因", "取当月相对收益最高的两个月。盈亏方向按T收盘决策、T+1收盘成交、T+2收盘实现当段盈亏对齐，1为多头，−1为空头。净收益另含当日成交成本。"),
        ("数值精度", "逐日净收益绝对差大于1e-12计入不同日数。显示精度以下的微小差异保留在单元格数值中。"),
    ], columns=["项目", "说明"])
    with pd.ExcelWriter(OUT / "20%切换与现役_逐月收益对比.xlsx", engine="openpyxl",
                        datetime_format="yyyy-mm-dd") as writer:
        for name, frame in [("逐月收益", table.reset_index()), ("关键两月逐日", detail.reset_index()), ("计算口径", notes)]:
            frame.to_excel(writer, sheet_name=name, index=False)
            ws = writer.sheets[name]
            ws.freeze_panes = "B2"
            ws.auto_filter.ref = ws.dimensions
            for i, col in enumerate(frame.columns, 1):
                letter = get_column_letter(i)
                ws.column_dimensions[letter].width = 112 if col == "说明" else max(15, 2 * len(col) + 4)
                fmt = None
                if col in (SW, INC, "当月相对收益"):
                    fmt = "0.00%"
                elif col in (GAP, "日收益差百分点"):
                    fmt = "0.0000"
                elif col in (RATIO, OLD, "当日相对净值"):
                    fmt = "0.0000"
                if fmt:
                    for cell in ws[letter][1:]:
                        cell.number_format = fmt


def plot(monthly):
    font = font_manager.FontProperties(fname="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc").get_name()
    plt.rcParams.update({"font.family": font, "axes.unicode_minus": False, "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False})
    fig, (ratio_ax, gap_ax) = plt.subplots(2, 1, sharex=True, figsize=(12, 6.4),
                                          gridspec_kw={"height_ratios": [1.55, 1]})
    fig.subplots_adjust(left=.09, right=.965, bottom=.14, top=.87, hspace=.22)
    fig.suptitle("20% 牛熊切换与固定现役期货的月度差距", x=.09, ha="left", fontsize=19, weight="bold")
    d = monthly["止日"]
    ratio_ax.plot(d, monthly[RATIO], color="#165f59", lw=2.5, label="自 IC 上市起算")
    ratio_ax.plot(d, monthly[OLD], color="#787a9b", lw=1.6, ls="--", label="自 2016 年初起算")
    ratio_ax.axhline(1, color="#515c60", lw=.8)
    ratio_ax.set_ylabel("切换净值 ÷ 现役净值")
    ratio_ax.legend(loc="upper left", frameon=False, ncol=2)
    gap = monthly[GAP]
    gap_ax.axhline(0, color="#586367", lw=.8)
    gap_ax.bar(d, gap, width=23, color=np.where(gap >= 0, "#177d72", "#b75e42"))
    gap_ax.set_ylabel("当月收益差（百分点）")
    for month in (gap.idxmax(), gap.nlargest(2).index[-1], gap.idxmin()):
        x, y = d[month], gap[month]
        gap_ax.annotate(f"{month}  {y:+.2f}", (x, y), xytext=(-4, 5) if y >= 0 else (6, -3),
                        textcoords="offset points", ha="right" if y >= 0 else "left",
                        va="bottom" if y >= 0 else "center", fontsize=9)
    gap_ax.set_ylim(min(gap) - 12, max(gap) + 14)
    for ax in (ratio_ax, gap_ax):
        ax.grid(axis="y", alpha=.17)
    gap_ax.xaxis.set_major_locator(mdates.YearLocator(1))
    gap_ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    gap_ax.set_xlim(d.iloc[0] - pd.Timedelta(days=50), d.iloc[-1] + pd.Timedelta(days=19))
    fig.text(.09, .04, "每月按日净收益复利。首月自 2015-04-16 起，末月截至 2026-12-08。", color="#586367")
    fig.savefig(OUT / "20%切换与现役_月度差距.png", dpi=156)
    plt.close(fig)


if __name__ == "__main__":
    monthly, detail = compare()
    workbook(monthly, detail)
    plot(monthly)
