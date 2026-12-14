"""Offline diagnostics of shock absorption and CITIC industry leadership in bear regimes."""
import argparse
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.industry_bear_reversals import EDITIONS, market_features
from backtest.industry_cycle import futures_market, market_forward
from backtest.industry_hierarchy_cycle import baskets
from backtest.industry_switch import BASE, BREADTH, INDEX, ROOT, RUNS, leg_scores
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.run_manifest import artifact_record, write_manifest

PREV = RUNS / "20261213-bear-reversals-r1"
DAILY = PREV / "outputs/daily.parquet"
AMOUNT = PREV / "inputs/amount.csv"
PRICES = BREADTH / "index_closes.parquet"
QUOTES = BASE / "contracts.csv.gz"
ROSTER = RUNS / "20261209-industry-hierarchy-backtest/rosters/CITIC_L1.parquet"
RANKS = RUNS / "20261210-citic-l1-selection-audit/行业名单与选法核查.xlsx"
PLAN = ROOT / "docs/plans/2026-12-13-industry-relief-path.md"
HORIZONS = (1, 3, 5, 10, 20)


def cash_roundtrips(market, horizon=5):
    """Staggered books, each flat before the next independent trade."""
    dates = market["index"]
    pos = np.arange(len(dates))
    period = horizon + 2
    targets = pd.DataFrame({k: ((pos - k) % period < horizon) & (pos >= k) for k in range(period)},
                           index=dates, dtype=float)
    books = batch_close_ledgers(market, targets, cost_bps=3.)
    result = pd.Series(np.nan, index=dates)
    for k, book in books.items():
        entries = pos[(pos % period == k) & (pos + horizon + 1 < len(pos))]
        exits = entries + horizon + 1
        # T+1 entry cost, T+2 through T+h+1 marks and T+h+1 exit cost.
        np.testing.assert_array_equal(book.decision_signal.iloc[entries], 0)
        np.testing.assert_array_equal(book.decision_signal.iloc[exits], 0)
        result.iloc[entries] = (book.equity.iloc[exits].to_numpy()
                                / book.equity.iloc[entries].to_numpy() - 1)
    return result


def separated(flags):
    """Only the first date of a spell, suppress further starts in the next five sessions."""
    flags = flags.fillna(False).astype(bool)
    starts = flags & ~flags.shift(fill_value=False)
    last = -6
    keep = np.zeros(len(flags), bool)
    for i in np.flatnonzero(starts):
        if i - last > 5:
            keep[i] = True
            last = i
    return pd.Series(keep, index=flags.index)


def reaction_history():
    d = pd.read_parquet(DAILY)
    prices = pd.read_parquet(PRICES)
    amounts = pd.read_csv(AMOUNT, index_col="date", parse_dates=True).amount
    close = prices[INDEX]
    original = market_features(close, amounts)
    plain = market_features(close, pd.Series(1., index=close.index))
    pd.testing.assert_series_equal(original.relief.loc[d.index], d.relief, check_dtype=False)
    if d.relief.isna().any() or plain.relief.loc[d.index].isna().any():
        raise ValueError("incomplete shock comparison")
    returns = close.pct_change(fill_method=None)
    impact = returns.abs() / amounts
    prev = pd.concat({k: impact.shift(k) for k in range(1, 5)}, axis=1).loc[d.index]
    if prev.isna().any().any():
        raise ValueError("missing pressure readings")
    loc = close.index.get_indexer(d.index) - prev.idxmax(axis=1).to_numpy()
    d["shock_date"] = close.index[loc]
    d["shock_return"] = returns.iloc[loc].to_numpy()
    d["price_only"] = plain.relief.loc[d.index].astype(bool)
    d["relief"] = d.relief.astype(bool)
    d["bear"] = d.bull.eq(0) & d.industry.notna()
    d["isolated"] = separated(d.bear & d.relief)
    blend = prices[["000905.SH", "000852.SH"]].pct_change(fill_method=None).mean(axis=1, skipna=False)
    paths = pd.DataFrame({h: market_forward(blend, h) for h in range(1, 21)}).loc[d.index]
    for h in (5, 20):
        np.testing.assert_allclose(paths[h], d[f"spot{h}"], atol=1e-12, rtol=0, equal_nan=True)
    for h in HORIZONS:
        d[f"spot{h}"] = paths[h]
    d["worst5"] = paths.loc[:, 1:5].min(axis=1, skipna=False)
    d["next5"] = (1 + d.spot10) / (1 + d.spot5) - 1
    d["next10"] = (1 + d.spot20) / (1 + d.spot10) - 1
    quotes = pd.read_csv(QUOTES, parse_dates=["date"])
    market = futures_market(quotes, d.index)
    d["net5"] = cash_roundtrips(market)
    d["net10"] = cash_roundtrips(market, 10)
    return d, paths


def match_relief(d):
    """A descriptive, same-episode nearest return match. No realized return in distance."""
    rows = []
    valid = d.bear & d.relief & d.spot5.notna()
    for t, event in d[valid & d.flip].iterrows():
        p = d[valid & ~d.flip & d.episode.eq(event.episode)].copy()
        p["distance"] = abs(d.index.get_indexer(p.index) - d.index.get_loc(t))
        p["move_diff"] = (p.market20 - event.market20).abs()
        p = p[p.distance >= 5].sort_values(["move_diff", "distance"], kind="stable")
        row = dict(date=t, market20=event.market20, spot5=event.spot5, candidates=len(p))
        if len(p):
            peer = p.iloc[0]
            row.update(peer_date=p.index[0], peer_move=peer.market20, peer5=peer.spot5,
                       spot_diff=event.spot5-peer.spot5, net_diff=event.net5-peer.net5)
        rows.append(row)
    return pd.DataFrame(rows)


def group_stats(label, frame):
    row = dict(group=label, count=len(frame), episodes=frame.episode.nunique())
    for col in ["spot1", "spot3", "spot5", "spot10", "spot20", "net5", "net10", "gap5", "next5", "next10"]:
        values = frame[col].dropna()
        row["n_" + col] = len(values)
        row["up_" + col] = int(values.gt(0).sum())
        row["avg_" + col] = values.mean()
        row["med_" + col] = values.median()
    return row


def comparisons(d):
    b = d[d.bear]
    f = b[b.flip]
    rows = []
    for label, sample in [("翻多", f), ("翻多去两例", f[~f.known]), ("熊市可比日", b),
                          ("非翻多日", b[~b.flip]), ("翻多时现役空", f[f.ew.eq(-1)]),
                          ("翻多时现役空去两例", f[f.ew.eq(-1) & ~f.known])]:
        for tag, mask in [("全部", sample.bear), ("缓和", sample.relief), ("未缓和", ~sample.relief),
                          ("纯价格缓和", sample.price_only),
                          ("两者都有", sample.relief & sample.price_only),
                          ("仅含成交额", sample.relief & ~sample.price_only),
                          ("仅纯价格", ~sample.relief & sample.price_only),
                          ("两者都无", ~sample.relief & ~sample.price_only)]:
            rows.append(group_stats(f"{label} / {tag}", sample[mask]))
    rows.append(group_stats("翻多且缓和 / 共同满20日", f[f.relief & f.spot20.notna()]))
    rows.append(group_stats("熊市缓和首日 / 间隔大于5日", b[b.isolated]))
    for label, sample in [("翻多且缓和", f[f.relief]), ("熊市缓和", b[b.relief])]:
        rows.append(group_stats(label + " / 下跌冲击", sample[sample.shock_return < 0]))
        rows.append(group_stats(label + " / 上涨冲击", sample[sample.shock_return > 0]))
    for t, sample in b.groupby("episode_start"):
        for tag, mask in [("缓和", sample.relief), ("未缓和", ~sample.relief), ("首日去重", sample.isolated)]:
            rows.append(group_stats(f"{t.date()} / {tag}", sample[mask]))
    return pd.DataFrame(rows)


def industry_inputs():
    raw = pd.read_parquet(ROSTER)
    selected = raw[raw.lookback.eq(252) & raw.n.eq(8)]
    by_month = {r.first_return.to_period("M"): r for r in selected.itertuples()}
    if len(by_month) != len(selected):
        raise ValueError("ambiguous industry month")
    rank = pd.read_excel(RANKS, sheet_name="逐行业排名底稿", usecols=["持有月", "行情代码", "行业"])
    names = rank.set_index(["持有月", "行情代码"]).行业
    if not names.index.is_unique:
        raise ValueError("ambiguous industry label")
    panels = {p.stem.split("-")[-1]: pd.read_parquet(p) for p in EDITIONS}
    legs = pd.concat([baskets(panel, 252, [8])[0][8][['top', 'stable']] for panel in panels.values()])
    return by_month, names, panels, legs


def sector_day(t, returns, top, stable):
    """Relative to the equal-weight industry mean, both legs have additive daily attribution."""
    if len(set(top)) != 8 or len(set(stable)) != 8:
        raise ValueError("expected eight distinct sectors per leg")
    r = returns.loc[sorted(set(top) | set(stable))]
    if r.isna().any() or not np.isfinite(r).all():
        raise ValueError("missing sector return")
    center = returns.mean()
    w1 = r.index.isin(top).astype(float) / 8
    w2 = r.index.isin(stable).astype(float) / 8
    data = pd.DataFrame({"date": t, "code": r.index, "sector": r.to_numpy(), "center": center,
                         "weight": w1 - w2, "in_top": w1 > 0, "in_low": w2 > 0})
    data["bp"] = (data.sector - center) * data.weight * 1e4
    np.testing.assert_allclose(data.bp.sum(), 1e4 * (r[top].mean() - r[stable].mean()), atol=1e-9)
    return data


def replay(legs, changes):
    """Remove the specified four daily contributions, keeping all previous history fixed."""
    test = legs.copy()
    test.loc[test.index[-4:], "top"] -= np.asarray(changes) / 1e4
    path = leg_scores(test).factor_value.round(4)
    return float(path.iloc[-1]), bool(path.iloc[-1] > 0 and path.iloc[-2] < 0)


def attribute_window(t, d, by_month, labels, panels, all_legs):
    legs = all_legs.loc[:t].tail(65)
    if len(legs) < 65 or legs.isna().any().any():
        raise ValueError(f"signal history incomplete at {t}")
    days = legs.index[-4:]
    records = []
    for day in days:
        month = day.to_period("M")
        row = by_month[month]
        if not row.ranked_on < row.first_return <= day:
            raise ValueError("lookahead in monthly selection")
        r = panels[str(row.edition)].loc[day]
        top, stable = row.top.split("|"), row.stable.split("|")
        np.testing.assert_allclose([r[top].mean(), r[stable].mean()], legs.loc[day], rtol=0, atol=1e-13)
        table = sector_day(day, r, top, stable)
        table["name"] = [labels.loc[(str(month), code)] for code in table.code]
        table["event"] = t
        records.append(table)
    detail = pd.concat(records, ignore_index=True)
    by_sector = detail.pivot(index="date", columns="code", values="bp").fillna(0)
    actual = d.spread.loc[days] * 1e4
    np.testing.assert_allclose(by_sector.sum(axis=1), actual, atol=1e-9)
    score, flip = replay(legs, np.zeros(4))
    if score != d.at[t, "score"] or flip != d.at[t, "flip"]:
        raise ValueError(f"unreconciled signal on {t}")
    total = actual.sum()
    zero, zero_flip = replay(legs, actual)
    summary = dict(date=t, known=d.at[t, "known"], flip=flip, first4=d.at[t, "first4"],
                   gross_bp=total, score=score, zero_score=zero, zero_flip=zero_flip,
                   top_bp=detail.loc[detail.weight > 0, "bp"].sum(),
                   low_bp=detail.loc[detail.weight < 0, "bp"].sum(),
                   spot5=d.at[t, "spot5"], spot20=d.at[t, "spot20"])
    contrib = []
    for code, series in by_sector.items():
        data = detail[detail.code.eq(code)]
        if data.weight.eq(0).all():
            continue
        new_score, new_flip = replay(legs, series)
        side = "领涨" if data.weight.min() >= 0 else "低波" if data.weight.max() <= 0 else "跨组"
        contrib.append(dict(event=t, code=code, name=data.name.iloc[-1], side=side,
                            sector_bp=series.sum(), pos_days=int(series.gt(0).sum()),
                            remains4=bool((actual - series > 1e-9).all()),
                            new_score=new_score, new_flip=new_flip))
    ranked = pd.DataFrame(contrib).sort_values("sector_bp", ascending=False, kind="stable")
    most = ranked.iloc[0]
    summary.update(largest=most["name"], largest_bp=most.sector_bp,
                   pos_count=int((ranked.sector_bp > 0).sum()), active=len(ranked),
                   break4=int((~ranked.remains4).sum()) if summary["first4"] else None,
                   lose_positive=int(ranked.new_score.le(0).sum()) if score > 0 else None,
                   lose_flip=int((~ranked.new_flip).sum()) if flip else None)
    return summary, ranked, detail

def study():
    d, paths = reaction_history()
    sample = d[d.bear & d.flip]
    cols = ["date", "episode_start", "ew", "market20", "shock_date", "shock_return",
            "relief", "price_only", "spot1", "spot3", "spot5", "worst5", "net5", "gap5",
            "spot10", "net10", "spot20", "next5", "next10"]
    events = sample.rename_axis("date").reset_index()[cols]
    selected = d.index[d.bear & (d.first4.eq(True) | d.flip)]
    inputs = industry_inputs()
    windows, sectors, days = zip(*(attribute_window(t, d, *inputs) for t in selected))
    frames = {"events": events, "matches": match_relief(d), "groups": comparisons(d),
              "windows": pd.DataFrame(windows), "sectors": pd.concat(sectors, ignore_index=True),
              "daily_sector": pd.concat(days, ignore_index=True)}
    history = d.loc[d.bear, ["episode_start", "relief", "price_only", "isolated", "flip", "market20",
                             "shock_date", "shock_return", "net5", "net10", "gap5", "first4"]].join(paths.add_prefix("day"))
    return frames, history


LABELS = {
    "date": "观察日", "episode_start": "熊市确认日", "ew": "现役方向", "market20": "全指过去20日",
    "shock_date": "此前4日冲击最大日", "shock_return": "该日全指收益", "relief": "冲击缓和",
    "price_only": "纯价格缓和", "worst5": "前5日最低累计", "net5": "期货做多5日净收益",
    "net10": "期货做多10日净收益", "gap5": "5日切换减现役", "next5": "第6至10日", "next10": "第11至20日",
    "candidates": "候选日数", "peer_date": "对照日", "peer_move": "对照全指过去20日",
    "peer5": "对照宽基5日", "spot_diff": "宽基5日差", "net_diff": "期货5日差",
    "group": "分组", "count": "信号日数", "episodes": "熊市段数", "known": "两次已知案例",
    "flip": "当日翻多", "first4": "首次四连胜", "gross_bp": "四日差合计bp", "score": "实际分数",
    "zero_score": "四日差归零后分数", "zero_flip": "归零后当日翻多", "top_bp": "领涨组贡献bp",
    "low_bp": "低波组贡献bp", "largest": "最大贡献行业", "largest_bp": "最大贡献bp",
    "pos_count": "正贡献数", "active": "有效行业数", "break4": "单独替换打破连胜数",
    "lose_positive": "替换使分数非正数", "lose_flip": "替换使当日不翻多数",
    "event": "窗口末日", "code": "代码", "name": "行业", "side": "所属组",
    "sector_bp": "单行业贡献bp", "pos_days": "正贡献天数", "remains4": "替换后四连胜",
    "new_score": "替换后分数", "new_flip": "替换后当日翻多", "sector": "行业收益",
    "center": "行业均值", "weight": "净权重", "in_top": "在领涨组", "in_low": "在低波组",
    "bp": "日贡献bp", "isolated": "缓和首日去重", "note": "说明", "item": "口径",
    **{f"spot{h}": f"宽基{h}日" for h in HORIZONS},
    **{f"day{h}": f"第{h}日累计" for h in range(1, 21)},
}
for name in ["spot1", "spot3", "spot5", "spot10", "spot20", "next5", "next10", "net5", "net10", "gap5"]:
    for prefix, label in [("n_", "成熟数"), ("up_", "上涨数"), ("avg_", "均值"), ("med_", "中位数")]:
        LABELS[prefix+name] = LABELS[name] + label


def export_tables(out, frames, history):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    notes = pd.DataFrame([
        ("日期", "2015-04-16 至 2026-12-08。T 日收盘确认，T+1 收盘成交。第 1 日为 T+2 收盘。未满窗口留空。"),
        ("收益", "宽基为中证500与1000日收益等权。5日和10日期货从现金独立做多，含进出、换月与调仓单边3bp。"),
        ("动态账户", "5日切换减现役取上一轮两账户交易路径，含起点成交成本，末日收盘再平衡前结束。"),
        ("缓和", "全指绝对日收益除成交额。前4日高于过往60日第90分位且当日回落。对照去成交额分母。"),
        ("匹配", "同一熊市，窗口不重叠，按过去20日全指收益差绝对值最小匹配。可选事后日期。"),
        ("行业", "每个行业的日贡献等于其相对同版行业均值的收益乘净权重。重叠行业每日贡献为零。"),
        ("替换", "单独将一个行业四日收益换成逐日行业均值，保留其余历史和名单。实际四日跨月时逐日换权。"),
        ("翻多", "翻多为相邻两日由负转正。替换可能令信号提前转正，须区分当日不翻多与当日分数非正。"),
        ("边界", "研究复用了历史样本。10日期货持有净收益是读到5日回吐后增加的核算。无规则变动。"),
    ], columns=["item", "note"])
    sheets = {"口径": notes, "翻多后路径": frames["events"], "同段匹配": frames["matches"],
              "条件比较": frames["groups"], "四日归因": frames["windows"],
              "单行业替换": frames["sectors"], "逐日贡献": frames["daily_sector"],
              "可比日期": history.rename_axis("date").reset_index()}
    pct = {"market20", "shock_return", "worst5", "net5", "net10", "gap5", "next5", "next10",
           "peer_move", "peer5", "spot_diff", "net_diff", "sector", "center", "weight"}
    with pd.ExcelWriter(out / "冲击缓和与行业贡献.xlsx", engine="openpyxl") as writer:
        for title, frame in sheets.items():
            frame.rename(columns=LABELS).to_excel(writer, sheet_name=title, index=False)
            ws = writer.sheets[title]
            ws.freeze_panes = "B2"
            if title != "口径":
                ws.auto_filter.ref = ws.dimensions
            for i, key in enumerate(frame, 1):
                letter = get_column_letter(i)
                width = {"group": 35, "note": 108}.get(key, max(15, 2 * len(LABELS[key]) + 4))
                ws.column_dimensions[letter].width = width
                head, *cells = ws[letter]
                head.fill = PatternFill("solid", fgColor="164461")
                head.font = Font(bold=True, color="FFFFFF")
                for cell in cells:
                    if cell.is_date:
                        cell.number_format = "yyyy-mm-dd"
                    elif key in pct or key.startswith(("spot", "avg_", "med_", "day")):
                        cell.number_format = "0.00%;[Red]-0.00%;0.00%"
                    elif isinstance(cell.value, float):
                        cell.number_format = "0.00" if "bp" in key else "0.0000"
    plot(out, frames, history)


def plot(out, frames, history):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager, pyplot as plt
    from matplotlib.ticker import PercentFormatter

    font = font_manager.FontProperties(fname="/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    plt.rcParams.update({"font.family": font.get_name(), "axes.unicode_minus": False, "text.color": "#19344a",
                         "xtick.color": "#506477", "ytick.color": "#314d62", "axes.titlecolor": "#19344a"})
    fig = plt.figure(figsize=(12, 8))
    grid = fig.add_gridspec(2, 2, height_ratios=[1.12, 1], left=.095, right=.96, top=.90,
                            bottom=.11, wspace=.33, hspace=.54)
    top = fig.add_subplot(grid[0, :])
    path = history[history.relief & history.flip][[f"day{i}" for i in range(1, 11)]]
    x = np.arange(11)
    for (t, r), color in zip(path.iterrows(), ["#6b85ad", "#be5c34", "#7a9878", "#8e6a98", "#c19327"]):
        top.plot(x, np.r_[0, r], color=color, lw=1.6, alpha=.9, label=str(t.date()))
    top.plot(x, np.r_[0, path.mean()], color="#123b52", lw=3.3, marker="o", ms=4.3, label="五次均值")
    top.set_title("翻多与冲击缓和同时出现  |  成交后宽基累计收益", loc="left", pad=14, fontsize=15)
    top.set_xticks(x, ["成交"]+[f"第{i}日" for i in x[1:]])
    top.axhline(0, color="#9cadb7", lw=.8)
    top.axvline(5, color="#9cadb7", lw=.8, ls="--")
    top.yaxis.set_major_formatter(PercentFormatter(xmax=1, decimals=1))
    top.grid(axis="y", color="#e4e9ef")
    top.legend(ncol=6, loc="upper center", bbox_to_anchor=(.5, -.12), frameon=False, fontsize=10)
    for i, t in enumerate(frames["windows"].query("known").date):
        ax = fig.add_subplot(grid[1, i])
        data = frames["sectors"].query("event == @t").head(6)
        ax.barh(np.arange(len(data)), data.sector_bp, height=.61,
                color=["#11827c" if g == "领涨" else "#566da5" for g in data.side])
        ax.set_yticks(np.arange(len(data)), data.name)
        ax.set_title(f"{t.date()}    四日正贡献前六位（bp）", loc="left", pad=12, fontsize=13)
        ax.invert_yaxis()
        ax.set_xlim(0, 100)
        ax.grid(axis="x", color="#e4e9ef")
        for j, v in enumerate(data.sector_bp):
            ax.text(v + 1, j, f"{v:.1f}", va="center", fontsize=10)
    for ax in fig.axes:
        ax.spines[:].set_visible(False)
        ax.set_axisbelow(True)
        ax.tick_params(length=0, pad=6)
    fig.text(.095, .035, "绿色为领涨组跑赢行业均值，蓝色为低波组落后行业均值。上下图样本不同，2024 年 2 月 2 日未触发冲击缓和。", fontsize=10)
    fig.savefig(out / "反弹路径与行业贡献.png", dpi=130)
    plt.close(fig)


def run(dest):
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        run_dir = Path(tmp) / "complete"
        inputs, outputs = run_dir / "inputs", run_dir / "outputs"
        inputs.mkdir(parents=True)
        outputs.mkdir()
        shutil.copyfile(PLAN, inputs / "plan.md")
        frames, history = study()
        for key, frame in frames.items():
            frame.to_csv(outputs / f"{key}.csv", index=False)
        history.to_parquet(outputs / "paths.parquet")
        export_tables(outputs, frames, history)
        sources = [DAILY, AMOUNT, PRICES, QUOTES, ROSTER, RANKS, *EDITIONS, Path(__file__).resolve(),
                   ROOT / "backtest/industry_bear_reversals.py", ROOT / "backtest/industry_switch.py",
                   ROOT / "backtest/industry_hierarchy_cycle.py", ROOT / "backtest/industry_cycle.py",
                   ROOT / "backtest/intraday_flow_pilot.py", ROOT / "signals/equal_weight/generate_signal.py"]
        write_manifest(run_dir, {"status": "complete", "scope": "exploratory", "eligible_days": len(history),
                                 "flips": len(frames["events"]), "windows": len(frames["windows"]),
                                 "sources": [artifact_record(p, ROOT) for p in sources],
                                 "artifacts": [artifact_record(f, run_dir) for f in sorted(run_dir.glob("*/*"))]})
        run_dir.rename(dest)
    print(frames["events"].round(4).to_string(index=False))
    print(frames["matches"].round(4).to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)
