"""Render the fixed five-day historical account and event comparisons."""
import numpy as np
import pandas as pd

LABELS = {
    "family": "分类", "rule": "规则", "period": "期间", "days": "交易日数",
    "trades": "启动数", "different": "改变方向天数", "overlap": "与中信五日重合天数",
    "annual": "算术年化净收益", "sharpe": "夏普", "mdd": "最大回撤", "nav": "期末净值",
    "cost": "年化交易成本", "delta": "夏普差", "lo": "夏普差95%下界", "hi": "夏普差95%上界",
    "date": "决策日", "relief": "冲击缓和", "price": "纯价格缓和", "ew": "现役方向",
    "accepted": "启动五日", "accepted_relief": "启动缓和五日", "fill": "成交日", "restore": "回归成交日",
    "base": "单笔同期现役", "override": "单笔干预收益", "excess": "单笔净差", "ratio": "相对净值倍数",
    "triggers": "连续触发数", "last": "归因至", "relative": "区间相对收益",
    "position": "日序", "episode": "熊市确认", "known": "两次已知日期", "spot5": "宽基5日",
    "spot10": "宽基10日", "after5": "第6至10日", "index5": "全指5日", "index10": "全指10日",
    "persistent": "连续5目标为正", "active": "有效行业数", "positive": "正贡献行业数",
    "fraction": "正贡献占比", "majority": "是否过半", "largest": "最大正贡献占比",
    "common": "四套均可用", "cluster": "窗口组", "with_citic": "含中信缓和", "relief_cluster": "缓和组号",
    "first": "首个有效信号", "available": "区间有效日", "bear_days": "熊市有效日", "flips": "翻多数",
    "relief_flips": "缓和翻多数", "common_days": "共同熊市日", "common_flips": "共同期翻多",
    "group": "分组", "n": "事件数", "episodes": "熊市段数", "stay": "连多5日占比",
    "rho_spot5": "5日秩相关", "rho_after5": "后5日秩相关", "rho_persistent": "连多秩相关",
    "item": "项目", "note": "核算方法", "drawdown": "回撤",
}
for name in ["spot5", "spot10", "after5", "excess"]:
    for suffix, label in [("n", "成熟数"), ("up", "为正数"), ("mean", "均值"), ("median", "中位数")]:
        LABELS[f"{name}_{suffix}"] = LABELS[name] + label


def workbook(dest, tables):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    notes = pd.DataFrame([
        ("时间", "主账户从 IC 上市至 2026-12-08。真实 IC/IM，T+1 收盘执行，T+2 首段盈亏。含换月及单边 3bp。"),
        ("决策", "熊市行业由空翻多后，连续五个收盘目标为多，T+6 收盘回到届时现役。期内不延长。"),
        ("整段切换", "原方案牛市用现役，熊市跟随行业双向交易。行业信号不可用时回到现役。"),
        ("缓和五日", "前4日最大冲击超过更早60日的90%分位，T日回落到门槛内。纯价格版本去掉成交额分母。"),
        ("账户", "已知月为2024年2月、2026年11月。统计剔除当月收益，保留决策。配对区间按20日块抽取4000次。"),
        ("单笔", "只改变一次信号，进入前与现役同仓，包含回归成交成本。相邻独立试算的净差不可相加。"),
        ("连续归因", "相连的干预合并，按本次入场调仓前至下次入场调仓前计算相对净值，最后一段至截止收盘。"),
        ("跨体系", "五日持有区间相交时并组。每组取申万最早日，同日优先一级。剔除与中信缓和相交的整组。"),
        ("分散度", "按各行业相对全行业均值的四日净贡献统计正贡献比例。秩相关项和分组均值项分行列出。"),
        ("早期", "旧名单反推只作代理。早期500、1000未覆盖的日期不填值。行业正式版本从各自可核日期重新预热。"),
    ], columns=["item", "note"])
    sheets = [("口径", notes), ("期货账户", tables["metrics"]), ("单笔干预", tables["trades"]),
              ("连续归因", tables["reconciliation"]), ("事件统计", tables["summary"]),
              ("贡献广度", tables["breadth"]), ("事件明细", tables["events"]), ("缓和窗口重叠", tables["groups"]),
              ("历史覆盖", tables["coverage"]), ("早期现货", tables["early_events"]),
              ("早期覆盖", tables["early_coverage"])]
    pct = {"annual", "mdd", "cost", "base", "override", "excess", "relative", "fraction", "largest",
           "stay", "index5", "index10", "spot5", "spot10", "after5"}
    with pd.ExcelWriter(dest, engine="openpyxl") as writer:
        for title, frame in sheets:
            frame.rename(columns=LABELS).to_excel(writer, sheet_name=title, index=False)
            sheet = writer.sheets[title]
            sheet.freeze_panes = "C2" if title != "口径" else "B2"
            if title != "口径":
                sheet.auto_filter.ref = sheet.dimensions
            for i, key in enumerate(frame.columns, 1):
                letter = get_column_letter(i)
                sheet.column_dimensions[letter].width = {"note": 118, "group": 42, "period": 19}.get(
                    key, max(15, len(LABELS[key]) * 2 + 3))
                header, *cells = sheet[letter]
                header.fill = PatternFill("solid", fgColor="164461")
                header.font = Font(bold=True, color="FFFFFF")
                for cell in cells:
                    if cell.is_date:
                        cell.number_format = "yyyy-mm-dd"
                    elif key in pct or key.endswith(("_mean", "_median")):
                        cell.number_format = "0.00%;[Red]-0.00%;0.00%"
                    elif isinstance(cell.value, float):
                        cell.number_format = "0.0000"


def plot(dest, daily, tables):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager, pyplot as plt

    font = font_manager.FontProperties(fname="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    plt.rcParams.update({"font.family": font.get_name(), "axes.unicode_minus": False, "text.color": "#16384c",
                         "xtick.color": "#506477", "ytick.color": "#314d62", "axes.titlecolor": "#16384c"})
    fig, (nav, points) = plt.subplots(2, 1, figsize=(11.5, 8.6), height_ratios=[1.35, 1])
    fig.subplots_adjust(top=.92, left=.13, right=.91, bottom=.13, hspace=.53)
    growth = (1 + daily["net"]).cumprod()
    nav.set_title("五日规则的相对净值   |   各账户净值 ÷ 现役净值", loc="left", pad=12, fontsize=15)
    lines = [("中信一级_翻多五日", "#007f78"), ("申万一级_翻多五日", "#365c98"),
             ("中信一级_缓和五日", "#b77622")]
    for k, color in lines:
        ratio = growth[k] / growth["现役"]
        nav.plot(ratio.index, ratio, color=color, lw=2, label=k.replace("_"," · "))
        nav.annotate(f"{ratio.iloc[-1]:.3f}", (ratio.index[-1], ratio.iloc[-1]), xytext=(7, 0),
                     textcoords="offset points", color=color, va="center", weight="bold")
    nav.axhline(1, ls="--", color="#8296a0", lw=.9)
    nav.set_ylim(.73, 1.78)
    nav.legend(loc="upper left", frameon=False, ncol=3)
    nav.grid(axis="y", color="#e1e9ee")
    points.set_title("夏普差   |   五日规则减现役", loc="left", pad=14, fontsize=15)
    labels = [("中信一级","翻多五日"),("申万一级","翻多五日"),("申万二级","翻多五日"),
              ("申万三级","翻多五日"),("中信一级","缓和五日")]
    data = tables["metrics"].set_index(["family","rule","period"])
    y = np.arange(len(labels))
    for period, offset, color, label in [("上市以来", -.16, "#007f78", "全部 2,832 日"),
                                         ("去两个已知月", .16, "#b05837", "剔除 2024 年 2 月和 2026 年 11 月")]:
        values = [data.at[(k,rule,period),"delta"] for k,rule in labels]
        points.barh(y+offset, values, height=.28, color=color, label=label)
        for i, v in enumerate(values):
            points.text(v + np.sign(v)*.003, i+offset, f"{v:+.3f}", va="center",
                        ha="left" if v>0 else "right", fontsize=9.5)
    points.set_yticks(y, [f"{k} · {r}" for k,r in labels])
    points.invert_yaxis()
    points.set_xlim(-.085,.19)
    points.axvline(0, color="#8ea4ac", lw=.8)
    points.grid(axis="x", color="#e1e9ee")
    points.legend(loc="upper center", bbox_to_anchor=(.50,-.13), ncol=2, frameon=False)
    for ax in (nav, points):
        ax.spines[:].set_visible(False)
        ax.set_axisbelow(True)
        ax.tick_params(length=0, pad=6)
    fig.text(.13,.018,"2015-04-16 至 2026-12-08   |   IC / IM 次日收盘成交，单边 3 bp。剔除月份只改变收益统计，保留原交易路径。",fontsize=9.5)
    fig.savefig(dest, dpi=135)
    plt.close(fig)
