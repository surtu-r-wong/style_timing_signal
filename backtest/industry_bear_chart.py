"""Draw the decision-to-decision attribution from an immutable bear reversal run."""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def main():
    out = ROOT / "backtest/output/runs/20261213-bear-reversals-r1/outputs"
    events = pd.read_csv(out / "events.csv").query("lead").copy()
    a = pd.read_csv(out / "attribution.csv", parse_dates=["last"])
    font = matplotlib.font_manager.FontProperties(fname="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    plt.rcParams.update({"font.family": font.get_name(), "axes.unicode_minus": False,
                         "text.color": "#19344a", "xtick.color": "#506477", "ytick.color": "#314d62"})
    fig, (ax, nav) = plt.subplots(2, 1, figsize=(11, 8.3), height_ratios=[1.2, 1])
    fig.subplots_adjust(left=.19, right=.93, top=.91, bottom=.115, hspace=.53)
    for panel in [ax, nav]:
        panel.spines[:].set_visible(False)
        panel.tick_params(length=0, pad=7)
        panel.set_axisbelow(True)
    ax.set_title("现役仍空的九次翻多  |  连续分歧期净收益差（百分点）", loc="left", fontsize=15, pad=17)
    y, gap = np.arange(len(events)), 100 * events.lead_gap
    colors = ["#ba5537" if x < 0 else "#087d79" for x in gap]
    ax.barh(y, gap, color=colors, height=.6)
    ax.axvline(0, color="#91a8b1", lw=.9)
    ax.set_xlim(-24, 62)
    ax.set_yticks(y, [f"{r.date}    {int(r.lead_days):2d} 日" for r in events.itertuples()])
    ax.invert_yaxis()
    ax.grid(axis="x", color="#e4e9ef")
    for i, v in enumerate(gap):
        ax.text(v + np.sign(v)*.7, i, f"{v:+.2f}", va="center", ha="left" if v>=0 else "right", fontsize=10)
    nav.set_title("切换账户净值 ÷ 现役净值  |  按方向分歧区间末端累计", loc="left", fontsize=15, pad=19)
    for label, series, color in [("全部区间", a.log_gap, "#087d79"),
                                 ("两次已知分歧的相对贡献设为零", a.log_gap.mask(a.known, 0.), "#ba5537")]:
        value = np.exp(series.cumsum())
        nav.step(a["last"], value, where="post", lw=2.2, color=color, label=label)
        nav.annotate(f"{value.iloc[-1]:.3f}", (a["last"].iloc[-1], value.iloc[-1]),
                     xytext=(8, 0), textcoords="offset points", va="center", color=color, weight="bold")
    nav.set_ylim(.4, 1.38)
    nav.axhline(1, color="#91a8b1", lw=1, ls="--")
    nav.grid(axis="y", color="#e4e9ef")
    nav.legend(loc="upper left", frameon=False, ncol=2)
    fig.text(.19, .035, "2015-04-16 至 2026-12-08    IC / IM 实际合约    次日收盘成交    单边 3 bp    已知两次为 2024-02-02 和 2026-11-23", fontsize=9)
    fig.savefig(ROOT / "docs/reports/2026-12-13-industry-bear-reversals.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    main()
