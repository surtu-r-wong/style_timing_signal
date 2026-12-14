"""Chinese workbook for the paired index review sensitivity study."""

import pandas as pd
import xlsxwriter

LABEL = {
    "spot": "现货",
    "futures": "期货",
    "500": "指数",
    "1000": "指数",
    "等权": "指数",
}
BOOK = "调样对择时的影响.xlsx"


def chart(out):
    from matplotlib import font_manager
    from matplotlib.figure import Figure
    import numpy as np

    font = font_manager.FontProperties(
        fname="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    )
    data = pd.read_csv(out / "metrics.csv").set_index(["pool", "rule", "period"])
    fig = Figure(figsize=(11.2, 7.7), dpi=145, facecolor="white")
    ink, gray = "#16334a", "#52697c"

    def label(x, y, text, size=11, color=ink, align="left"):
        fig.text(
            x,
            y,
            text,
            ha=align,
            va="center",
            color=color,
            fontproperties=font,
            fontsize=size,
        )

    label(0.046, 0.944, "中证 500 与 1000 调样对择时收益的影响", 20)
    label(
        0.046,
        0.888,
        "按时调样减去沿用旧成份一轮的年化收益，单位为基点。正值表示当期换股有利。",
        12,
        gray,
    )
    columns = ["2016至2020", "2021至2023", "2024起", "全期"]
    for j, name in enumerate(["2016–2020", "2021–2023", "2024 年以来", "全期"]):
        label(0.392 + 0.157 * j, 0.812, name, 12, align="center")
    lines = [
        ("500", "500", "中证 500"),
        ("1000", "1000", "中证 1000"),
        ("等权", "等权", "两指数各半"),
        ("spot", "现役", "现货  ·  slope20"),
        ("spot", "中证二级126×8", "现货  ·  中证二级 126×8"),
        ("spot", "申万三级126×3", "现货  ·  申万三级 126×3"),
        ("futures", "现役", "期货  ·  现役等权"),
        ("futures", "中信一级_整段切换", "期货  ·  中信一级牛熊切换"),
        ("futures", "中信一级_翻多五日", "期货  ·  中信一级翻多五日"),
        ("futures", "中信一级_缓和五日", "期货  ·  中信一级缓和五日"),
        ("futures", "申万一级_翻多五日", "期货  ·  申万一级翻多五日"),
    ]
    for i, (pool, rule, name) in enumerate(lines):
        y = 0.758 - i * 0.053 - 0.016 * (i >= 3) - 0.016 * (i >= 6)
        label(0.048, y, name, 11)
        for j, period in enumerate(columns):
            value = data.loc[(pool, rule, period), "impact"] * 10000
            x = 0.392 + 0.157 * j
            color = np.array([0.06, 0.43, 0.42] if value >= 0 else [0.71, 0.28, 0.17])
            frac = min(0.96, abs(value) / 105 + 0.055)
            ax = fig.add_axes([x - 0.076, y - 0.024, 0.152, 0.048])
            ax.set_axis_off()
            ax.axvspan(0, 1, color=1 - (1 - color) * frac)
            label(
                x, y, f"{value:+.1f}", 12.5, "white" if frac > 0.67 else ink, "center"
            )
    label(
        0.046,
        0.111,
        "全期为 2015-04-16 至 2026-12-08，含分期表未列出的 2015 年。100 个基点等于 1 个百分点。",
        10.5,
        gray,
    )
    label(
        0.046,
        0.071,
        "沿用原信号与交易路径。期货保持原基差和成本，旧成份结果为事后估算。",
        10.5,
        gray,
    )
    fig.savefig(out / "调样影响.png")


def workbook(out):
    def load(file):
        x = pd.read_csv(out / f"{file}.csv")
        if "pool" in x:
            x.loc[x.rule.eq("现役") & x.pool.eq("spot"), "rule"] = "现役 slope20"
            x.loc[x.rule.eq("现役") & x.pool.eq("futures"), "rule"] = "现役等权"
            x["pool"] = x.pool.map(LABEL)
        return x

    metrics, windows, intervals, grid = map(
        load, ["metrics", "windows", "intervals", "grid"]
    )
    events = load("events").query("included_event")
    times = {
        "full": "各自全期",
        "late": "2024起",
        "train": "2016至2020",
        "validation": "2021至2023",
    }
    grid["window"] = grid.window.map(times)
    grid["flip"] = grid.flip.map({True: "改变", False: "不变"})
    intervals["type"] = intervals.type.map({"absolute": "自身", "relative": "相对现役"})
    with xlsxwriter.Workbook(out / BOOK, {"constant_memory": True}) as book:
        book.set_properties({"title": "中证500与中证1000调样对择时的影响"})

        def fmt(**kw):
            return book.add_format(
                {
                    "font_name": "Microsoft YaHei",
                    "font_size": 10,
                    "valign": "vcenter",
                    "font_color": "#19354A",
                    **kw,
                }
            )

        title = fmt(
            bg_color="#14314A", font_size=14, bold=True, font_color="white", indent=1
        )
        note = fmt(bg_color="#E7F1F2", font_color="#1A5F63", indent=1)
        header = fmt(bg_color="#25616A", font_color="white", align="center", bold=True)
        styles = {}
        for even, bg in enumerate(["#FFFFFF", "#F1F6F9"]):
            for typ, pattern in {
                "s": "General",
                "i": "0",
                "f": "0.000;-0.000;0.000",
                "p": "0.00%;-0.00%;0.00%",
                "b": "+0.0;-0.0;0.0",
            }.items():
                styles[even, typ] = fmt(
                    bg_color=bg,
                    num_format=pattern,
                    align="left" if typ == "s" else "right",
                    indent=1,
                )

        def sheet(name, caption, hint, data, spec):
            fields = [part.split("/") for part in spec.split()]
            ws = book.add_worksheet(name)
            ws.hide_gridlines(2)
            ws.freeze_panes(3, 2)
            ws.set_zoom(90)
            ws.set_landscape()
            ws.fit_to_pages(1, 0)
            ws.repeat_rows(0, 2)
            last = len(fields) - 1
            for i, height in enumerate([34, 25, 25]):
                ws.set_row(i, height)
            ws.merge_range(0, 0, 0, last, caption, title)
            ws.merge_range(1, 0, 1, last, hint, note)
            for j, (key, text, kind, width) in enumerate(fields):
                ws.set_column(j, j, int(width))
                ws.write(2, j, text, header)
                if kind == "b":
                    ws.conditional_format(
                        3,
                        j,
                        len(data) + 2,
                        j,
                        dict(
                            type="data_bar",
                            bar_color="#94D3C4",
                            bar_negative_color="#F3B6A6",
                            bar_solid=True,
                            bar_axis_position="middle",
                        ),
                    )
            chosen = data[[v[0] for v in fields]]
            for k, row in enumerate(chosen.itertuples(index=False, name=None)):
                ws.set_row(k + 3, 19)
                for j, value in enumerate(row):
                    style = fields[j][2]
                    if pd.isna(value):
                        value = None
                    elif style == "b":
                        value *= 10000
                    ws.write(k + 3, j, value, styles[k % 2, style])
            ws.autofilter(2, 0, len(data) + 2, last)

        lead = "pool/账户/s/10 rule/规则/s/25 period/区间/s/16 "
        summary = (
            "annual/原年化/p/13 delayed/延后年化/p/14 impact/换股影响bp/b/18 "
            "sharpe/原夏普/f/12 delayed_sharpe/延后夏普/f/13 gap/原夏普差/f/13 "
            "delayed_gap/延后夏普差/f/15 mdd/原回撤/p/12 delayed_mdd/延后回撤/p/13"
        )
        key = metrics.loc[
            (metrics.pool == "指数")
            | metrics.rule.str.contains("现役|_")
            | (
                (metrics.pool == "现货")
                & metrics.rule.isin(["中证二级126×8", "申万三级126×3"])
            )
        ].copy()
        key["order"] = key.pool.map({"指数": 0, "现货": 1, "期货": 2}) * 2 + (
            ~key.rule.str.startswith("现役")
        ).astype(int)
        key = key.sort_values("order", kind="stable")
        sheet(
            "核心结果",
            "中证 500 与 1000  |  按时调样与沿用一轮旧成份",
            "2015-04-16 至 2026-12-08。影响为原年化减延后年化。夏普差相对各池现役，指数行不比较。期货固定原基差和成本。",
            pd.concat([key[key.period.eq(p)] for p in ["全期", "2024起", "去两月"]]),
            lead + summary,
        )
        sheet(
            "账户分期",
            "01   分期年化、夏普与最大回撤",
            "年化按 245 日算术均值。去两月剔除 2024 年 2 月及 2026 年 11 月。双合约从 2022-07-26 起。固定行业在无信号时持现金。",
            metrics,
            lead + "days/交易日/i/10 " + summary,
        )
        sheet(
            "收益拆分",
            "02   换股影响的来源  |  年化基点",
            "两条指数腿之和等于总影响，多空之和也等于总影响。行业项基于中信一级权重差，剩余为行业内差异。前 N 日各列为累计窗口，不能相加。",
            metrics,
            lead
            + "impact/总影响/b/14 leg500/来自500/b/14 leg1000/来自1000/b/14 long_impact/多头/b/14 "
            "short_impact/空头/b/14 allocation/行业项/b/14 relative/相对现役/b/14 d5/前5日/b/13 d20/前20日/b/13 d60/前60日/b/13",
        )
        sheet(
            "敏感性",
            "03   不同估算方法  |  年化基点",
            "主口径只改成员，留任股相对权重固定。发布减旧篮子包含跟踪误差。月末后仅计入调样月结束后的差额。所有口径保持信号不变。",
            metrics,
            lead
            + "impact/主口径/b/15 all_weights/连权重重置/b/17 funded/等额替换/b/15 gross/不扣分红/b/15 "
            "after_month/仅月末后/b/15 no_exit/去退市股/b/15 official_less_old/发布减旧篮子/b/18 "
            "interim/期中变化/b/14 combined/定期加期中/b/17",
        )
        sheet(
            "逐期调样",
            "04   23 轮定期调样  |  两指数分别核算",
            "按调样前后月末名单配对。收益差为新旧篮子各自复利后相减，最后一期截至 2026-12-08。跨指数抵消为组合单边权重，两行重复列示。",
            events,
            "index/指数/i/10 event/生效日/s/16 last/计至/s/16 added/调入数/i/11 from_other/来自另一指数/i/17 "
            "incoming/调入权重/p/14 outgoing/调出权重/p/14 blend_offset/跨指数抵消/p/15 sector_turnover/行业权重迁移/p/17 "
            "largest_sector/变动最大行业/s/19 sector_move/权重变化/b/14 gap_5/5日差bp/b/14 gap_20/20日差bp/b/14 "
            "gap_60/60日差bp/b/14 gap_cycle/本期差bp/b/14",
        )
        sheet(
            "调样窗口",
            "05   剔除生效日前后收益的独立检查",
            "宽度为 5 指前后各 5 个交易日并含生效日。年化贡献按原区间天数折算，其余指标按保留日重算。窗口中的市场涨跌不能全部归因于调样。",
            windows,
            lead
            + "width/宽度/i/10 removed/剔除日数/i/12 contribution/年化贡献bp/b/17 annual_without/剔除后年化/p/16 "
            "sharpe_without/剔除后夏普/f/15 gap_without/剔除后夏普差/f/17 relative_contribution/相对贡献bp/b/17",
        )
        sheet(
            "分轮区间",
            "06   按整轮重抽样  |  年化基点",
            "不含 2015 年最初 41 个交易日。23 轮等概率有放回抽取 5,000 次，按总日数折算，区间未校正多重比较。留一轮给出逐一剔除后的范围。",
            intervals[intervals.pool.ne("指数") | intervals.type.eq("自身")],
            "pool/账户/s/10 rule/规则/s/25 type/口径/s/15 positive/正贡献轮数/i/15 impact23/23轮影响/b/16 "
            "low/95%下界/b/15 high/95%上界/b/15 leave_low/留一轮最低/b/16 leave_high/留一轮最高/b/16",
        )
        sheet(
            "行业网格",
            "07   行业参数逐项对照  |  各自有效窗口",
            "胜负按夏普是否高于同窗现役判断。20 日收益为 T+1 至 T+21 收盘的 500 和 1000 各半现货组合。分类和参数之间共享行情。",
            grid,
            "pool/账户/s/10 family/分类/s/23 rule/规则/s/20 window/区间/s/16 start/开始/s/16 end/结束/s/16 "
            "days/天数/i/9 gap/原夏普差/f/14 delayed_gap/延后夏普差/f/15 flip/胜负/s/10 annual_impact/年化影响bp/b/16 "
            "strong20/判强20日/p/14 weak20/判弱20日/p/14 gap20/原强弱差/p/14 old_gap20/延后强弱差/p/15 "
            "combined_gap/含期中夏普差/f/17",
        )
        sheet(
            "期中名单",
            "08   两次定期调样之间观察到的名单变化",
            "从快照后首个交易日计入，表中日期不代表公告生效日。2026-02-25 的一只缺失权重用总权重差额估算，单独标记。",
            load("interim"),
            "index/指数/i/10 snapshot/快照日期/s/16 first/首个收益日/s/16 added/新增数/i/11 "
            "weight/新增权重/p/13 imputed/估计数/i/11 entries/调入/s/68 departures/调出/s/68",
        )
