"""同一 IC/IM 账本比较个股、行业和现役信号，并对齐已有开收盘对照。"""
from pathlib import Path
import numpy as np
import pandas as pd
from openpyxl.utils import get_column_letter

from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, sharpe, max_drawdown
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff

OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
INC, IND = "现役", "中信一级252日各8"
SW, PURE = "牛现役熊挑战者", "独立信号"
OPEN, CLOSE = "次日开盘", "次日收盘"
PERIODS = {"全期":("2016","2026-12-08"), "早期":("2016","2020"), "中段":("2021","2023"),
           "近期":("2024","2026-12-08"), "2024年2月":("2024-02","2024-02"), "2026年11月":("2026-11","2026-11")}


def open_account(market, tape, opening):
    # Mark old quantities to their own open, fill targets, then mark new quantities to their close.
    symbols = market["symbols"]
    new, old = np.ones(symbols.shape), np.ones(symbols.shape)
    idx = market["index"]
    for i, dt in enumerate(idx):
        for j, sym in enumerate(symbols[i]):
            if sym:
                new[i,j] = opening.at[(dt,sym)]
            if i and symbols[i-1,j]:
                old[i,j] = opening.at[(dt,symbols[i-1,j])]
    assert np.isfinite(new).all() and np.isfinite(old).all() and (new>0).all() and (old>0).all()
    k = tape.shape[1]
    equity = np.ones(k)
    qty = np.zeros((k,symbols.shape[1]))
    marks = np.ones(symbols.shape[1])
    values = np.zeros(tape.shape)
    fill_signals = tape.shift(1,fill_value=0).to_numpy()
    for i in range(len(idx)):
        before = equity
        fill_nav = before + (qty*(old[i]-marks)).sum(axis=1)
        desired = fill_signals[i,:,None] * market["weights"][i] * fill_nav[:,None] / new[i]
        same = symbols[i] == (symbols[i-1] if i else "")
        turn = np.where(same,abs(desired-qty)*new[i],abs(qty)*old[i]+abs(desired)*new[i]).sum(axis=1)
        marks = np.where(symbols[i] != "",market["new_price"][i],1.)
        equity = fill_nav + (desired*(marks-new[i])).sum(axis=1) - turn*.0003
        assert (equity>0).all() and (fill_nav>0).all()
        values[i] = equity/before-1
        qty = desired
    return pd.DataFrame(values,index=idx,columns=tape.columns)


def main():
    score = pd.read_parquet(OUT/"个股因子.parquet")
    meta = pd.read_csv(OUT/"规则.csv",index_col="规则")
    old = pd.read_parquet(RUNS/"20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet")["side"]
    prices = pd.read_csv(RUNS/"20261208-industry-cycle-r2/inputs/contracts.csv.gz",parse_dates=["date"])
    market = futures_market(prices,old.index)
    ds = market["index"]
    direct = np.sign(score).reindex(ds)
    direct[IND] = old["252_8_stable"].reindex(ds)
    direct[INC] = old["incumbent"].reindex(ds)
    common = direct.apply(lambda s: s.first_valid_index()).max()
    first_pnl = ds[ds.get_loc(common) + 2]
    PERIODS["最长共同全期"] = (first_pnl.strftime("%Y-%m-%d"), "2026-12-08")
    oldbook = pd.read_excel(RUNS/"20261211-bull-bear-direction/20%牛熊方向约束_自IC上市.xlsx",
                            sheet_name="逐日仓位与收益",usecols=["交易日","决策日牛熊（1牛0熊）"],index_col="交易日")
    bull = oldbook.iloc[:,0].reindex(ds)
    assert bull.notna().all()
    routed = direct.apply(lambda c: direct[INC].where(bull.ne(0) | c.isna(),c))
    signals = pd.concat({PURE:direct.fillna(0), SW:routed},axis=1).fillna(0)
    assert signals.isin([-1.,0.,1.]).all().all()
    inputs = RUNS/"20261211-challenger-execution"
    opening = pd.read_parquet(inputs/"合约开盘价.parquet").open
    close_rets = {}
    for start in range(0,signals.shape[1],16):
        for key, d in batch_close_ledgers(market,signals.iloc[:,start:start+16]).items():
            close_rets[key] = d.ret
    net = pd.concat({CLOSE:pd.DataFrame(close_rets),OPEN:open_account(market,signals,opening)},axis=1)
    ref = pd.read_excel(inputs/"期货挑战者三种成交时点.xlsx",sheet_name="逐日净收益",index_col="日期")
    assert ref.index.equals(ds)
    for fill in [CLOSE,OPEN]:
        for mode,rule,ref_name in [(PURE,INC,"固定现役期货"),(PURE,IND,"固定行业挑战者"),(SW,IND,"原20%牛熊切换")]:
            np.testing.assert_allclose(net[fill,mode,rule],ref[ref_name+"｜"+fill],atol=1e-12,rtol=0)
    metrics = []
    for (fill,mode,name), daily in net.items():
        if name == INC and mode == SW:
            continue
        for win,(lo,hi) in PERIODS.items():
            r = daily.loc[lo:hi]
            metrics.append([name,mode,fill,win,len(r),ann_return(r),sharpe(r),max_drawdown(r),(1+r).prod()-1])
    metrics = pd.DataFrame(metrics,columns=["规则","信号用法","成交","窗口","交易日","年化净收益","夏普","最大回撤","区间净收益"])
    summary = metrics.query("成交 == @CLOSE").pivot(index=["规则","信号用法"],columns="窗口",values="夏普")
    candidates = list(meta[~meta["同池直接选对照"]].index)
    early, intervals = [], []
    for mode in (PURE,SW):
        tab = summary.xs(mode,level="信号用法")
        anchor = tab.loc[IND,["早期","中段"]]
        early_rank = tab.loc[candidates,["早期","中段"]].sub(anchor).min(axis=1)
        winner = early_rank.idxmax()
        late = tab.loc[candidates,"近期"].idxmax()
        early.append([mode,winner,early_rank.max(),late])
        for rule in dict.fromkeys([winner,late]):
            for rival in [IND,INC]:
                for win in ["全期","近期"]:
                    lo,hi = PERIODS[win]
                    x = net[CLOSE,mode,rule].loc[lo:hi]
                    y = net[CLOSE,PURE if rival==INC else mode,rival].loc[lo:hi]
                    ci = paired_block_bootstrap_sharpe_diff(x,y,block=20,n=4000,seed=1211)
                    intervals.append([mode,rule,rival,win,ci["diff_sharpe"],ci["ci_lo"],ci["ci_hi"]])
    early = pd.DataFrame(early,columns=["用法","仅按2016–2023选取","早期两窗较小相对夏普差","事后近期最高"])
    intervals = pd.DataFrame(intervals,columns=["用法","规则","参照","窗口","夏普差","95%下界","95%上界"])
    available = direct[IND].notna()
    matched = {}
    for mode in [PURE,SW]:
        for rule in candidates+[IND]:
            matched[mode,rule] = signals[mode,rule].where(available,0 if mode==PURE else signals[PURE,INC])
    aligned = []
    tapes = pd.DataFrame(matched)
    for start in range(0,tapes.shape[1],16):
        for (mode,rule),book in batch_close_ledgers(market,tapes.iloc[:,start:start+16]).items():
            if rule == IND:
                np.testing.assert_allclose(book.ret,net[CLOSE,mode,IND],atol=1e-12)
            for win in ["全期","早期","中段","近期"]:
                lo,hi = PERIODS[win]
                r = book.ret.loc[lo:hi]
                aligned.append([mode,rule,win,sharpe(r),ann_return(r),max_drawdown(r)])
    aligned = pd.DataFrame(aligned,columns=["用法","规则","窗口","共同可用日口径夏普","年化净收益","最大回撤"])
    audits = pd.read_parquet(OUT/"覆盖核查.parquet").query("持有月 >= '2016-01'")
    coverage = audits.groupby("规则").agg(最少每边股数=("每边股数","min"),最多每边股数=("每边股数","max"),
            候选股中位数=("候选股","median"),平均领涨缺价占比=("领涨缺价占比","mean"),平均低波缺价占比=("低波缺价占比","mean"))
    match = []
    for name in meta[meta["同池直接选对照"]].index:
        rule = name.removesuffix("对照")
        for mode in [PURE,SW]:
            for win in ["全期","早期","中段","近期"]:
                match.append([rule,mode,win,summary.loc[(rule,mode),win],summary.loc[(name,mode),win],
                              summary.loc[(rule,mode),win] - summary.loc[(name,mode),win]])
    match = pd.DataFrame(match,columns=["分桶规则","用法","窗口","分桶夏普","同池同股数直接选夏普","差额"])
    monthly = (1+net.loc["2016":]).groupby(net.loc["2016":].index.to_period("M")).prod()-1
    monthly.index = monthly.index.astype(str)
    monthly.columns = ["｜".join(c) for c in monthly]
    notes = pd.DataFrame([
        ["对象","沪深北当日有成交A股；个股篮子产生信号，期货账户交易真实IC/IM。每月末用过去252个交易日收益和日波动分别排名，首尾有报价且至少240天有效。"],
        ["名单","两组分别等权，可重合。随后一个月固定名单构建等权日收益，无成交/缺价按零，不提前删除后来退市股票。未另计未记录的退市清算损失。"],
        ["分桶","市值按当月末流通市值等数量分5桶；行业按截至排名日已公布且已生效的最近一期国证一级年度名单。每桶每侧选N，少于2N只的桶不参与。无归属仅影响相应分桶及同池对照。"],
        ["公式","两篮子逐日日收益差，经20日复利、40日滚动标准化、tanh和5日平滑。正做多、负做空；行业独立账户缺信号空仓，切换缺信号用现役。"],
        ["窗口","主样本2016-01-04至2026-12-08。早期2016–20、中段2021–23、近期2024年至截止日。仅按前两窗选取以对行业基准的较小夏普差最大为准。"],
        ["最长共同窗",f"最晚就绪的规格在{common.date()}收盘得到首个有效信号，全体自{first_pnl.date()}起共同计入持仓收益，保留原2016年比较。"],
        ["成交","T收盘信号在T+1收盘成交，另测T+1开盘。真实分合约换月，单边3bp。2016年起个股规格全数有信号。算术年化日均×245，净值复利。"],
        ["试验","7个全市场N，6个市值桶N，6个行业桶N，共19个候选；另12个同池同股数直接排名对照。配对区间未校正多规格筛选。"],
    ],columns=["项目","说明"])
    with pd.ExcelWriter(OUT/"个股分桶期货回测.xlsx",engine="openpyxl") as wr:
        for sheet,frame in [("次日收盘夏普",summary.reset_index()),("绩效明细",metrics),("早期选取",early),
                            ("与同池直接选对比",match),("配对区间",intervals),("同步行业信号空窗",aligned),("股票池覆盖",coverage.reset_index()),
                            ("逐月收益",monthly.rename_axis("月").reset_index()),("研究口径",notes)]:
            frame.to_excel(wr,sheet_name=sheet,index=False)
            ws=wr.sheets[sheet]; ws.freeze_panes="B2";ws.auto_filter.ref=ws.dimensions
            for i,col in enumerate(frame,1):
                letter=get_column_letter(i);ws.column_dimensions[letter].width=115 if col=="说明" else max(16,len(col)*2+4)
                if col in ("年化净收益","最大回撤","区间净收益","平均领涨缺价占比","平均低波缺价占比") or "｜" in col: fmt="0.00%"
                elif pd.api.types.is_float_dtype(frame[col]): fmt="0.000"
                else: continue
                for cell in ws[letter][1:]:cell.number_format=fmt
    metrics.to_csv(OUT/"绩效.csv",index=False)
    print(early.to_string(index=False))
    print(summary.loc[[(r,m) for m in [PURE,SW] for r in list(candidates)+[IND] ] ,["早期","中段","近期","全期"]].round(3).to_string())
    print(intervals.round(3).to_string(index=False))

if __name__ == "__main__":
    main()
