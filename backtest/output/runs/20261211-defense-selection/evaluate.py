from importlib.util import spec_from_file_location, module_from_spec
import numpy as np
import pandas as pd
from openpyxl.utils import get_column_letter
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, sharpe, max_drawdown
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff
from select_baskets import OUT,RUNS,LOW,QUADS,METHODS,climate
from backtest.industry_hierarchy_inputs import OFFICE

PURE,MIX="独立挑战者","牛现役熊挑战者"
PERIODS={"全期":("2016-01-04","2026-12-08"),"2016–2020":("2016","2020"),
         "2021–2023":("2021","2023"),"近期":("2024-01-02","2026-12-08"),
         "2024年2月":("2024-02","2024-02"),"2026年11月":("2026-11","2026-11")}


def protection(legs):
    env=climate().reindex(legs.index)
    rows=[]
    for sample,(start,end) in {"全期完整月":("2016","2026-11"),"近期完整月":("2024","2026-11")}.items():
        frame=legs.loc[start:end]
        for key in METHODS:
            for scope,valid in [("该规则与低波共同有名单",frame[[key,LOW]].notna().all(axis=1)),
                                ("全部规则共同有名单",frame.notna().all(axis=1))]:
                for cond in ["压力日","20日分化","单日分化","市场下跌"]:
                    days=frame.index[valid & env[cond].reindex(frame.index).eq(True)]
                    if not len(days): continue
                    r=frame.loc[days,key]; m=env.loc[days,"市场"]; base=frame.loc[days,LOW]
                    rows.append([sample,scope,key,cond,len(days),m.mean(),r.mean(),(r-m).mean(),
                                 (r>m).mean(),(r-base).mean()])
    return pd.DataFrame(rows,columns=["区间","比较口径","规则","行情","样本日","市场日均","篮子日均",
                                      "相对市场日均超额","跑赢市场比例","相对低波日均超额"])


def main():
    scores=pd.read_parquet(OUT/"因子.parquet");legs=pd.read_parquet(OUT/"篮子日收益.parquet")
    assert set(scores)==set(METHODS) and set(legs)==set(METHODS)
    orig=pd.read_parquet(RUNS/"20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet")
    official=orig["side"]; inc=official.incumbent
    q=pd.read_csv(RUNS/"20261208-industry-cycle-r2/inputs/contracts.csv.gz",parse_dates=["date"])
    market=futures_market(q,orig.index); ds=market["index"]
    raw=np.sign(scores).reindex(ds).where(inc.reindex(ds).notna(),axis=0)
    pd.testing.assert_series_equal(raw[LOW],official["252_8_stable"].reindex(ds),check_names=False,check_freq=False)
    inc=inc.reindex(ds).fillna(0)
    old=pd.read_excel(RUNS/"20261211-bull-bear-direction/20%牛熊方向约束_自IC上市.xlsx",
                      sheet_name="逐日仓位与收益",index_col="交易日",usecols=["交易日","决策日牛熊（1牛0熊）"])
    bear=old.iloc[:,0].reindex(ds).eq(0)
    targets={}
    for key in METHODS:
        valid=raw[key].notna() & raw[LOW].notna()
        for k,side in [("实际",raw[key]),("配对低波",raw[LOW].where(valid))]:
            targets[PURE,key,k]=side.fillna(0)
            targets[MIX,key,k]=inc.where(~(bear&side.notna()),side)
    targets[PURE,"固定现役","实际"]=inc
    tape=pd.DataFrame(targets)
    close={}
    for i in range(0,len(tape.columns),20):
        close.update({k:v.ret for k,v in batch_close_ledgers(market,tape.iloc[:,i:i+20]).items()})
    close=pd.DataFrame(close)
    spec=spec_from_file_location("stock_bucket_eval",RUNS/"20261211-stock-cycle/evaluate.py")
    lib=module_from_spec(spec); spec.loader.exec_module(lib)
    inputs=RUNS/"20261211-challenger-execution"
    opening=lib.open_account(market,tape,pd.read_parquet(inputs/"合约开盘价.parquet").open)
    ref=pd.read_excel(inputs/"期货挑战者三种成交时点.xlsx",sheet_name="逐日净收益",index_col="日期")
    report=[]; boot=[]; raw_net={}
    for fill,books in [("次日收盘",close),("次日开盘",opening)]:
        for a,b,c in [(PURE,LOW,"固定行业挑战者"),(MIX,LOW,"原20%牛熊切换"),(PURE,"固定现役","固定现役期货")]:
            np.testing.assert_allclose(books[a,b,"实际"],ref[c+"｜"+fill],rtol=0,atol=1e-12)
        for key in METHODS:
            for mode in [PURE,MIX]:
                new=books[mode,key,"实际"]; base=books[mode,key,"配对低波"]
                for win,(start,end) in PERIODS.items():
                    x=new.loc[start:end]; y=base.loc[start:end]
                    report.append([key,mode,fill,win,len(x),raw[key].loc[x.index].notna().sum(),
                                   sharpe(x),ann_return(x),max_drawdown(x),(1+x).prod()-1,
                                   sharpe(y),sharpe(x)-sharpe(y)])
                    if fill=="次日收盘" and win in ["全期","近期"] and key!=LOW:
                        c=paired_block_bootstrap_sharpe_diff(x,y,block=20,n=2000,seed=1211)
                        boot.append([key,mode,win,c["diff_sharpe"],c["ci_lo"],c["ci_hi"]])
                raw_net[fill,mode,key]=new
    perf=pd.DataFrame(report,columns=["规则","用法","成交","区间","交易日","有效信号日","夏普","算术年化",
                                      "最大回撤","区间净收益","配对低波夏普","相对配对低波夏普差"])
    ci=pd.DataFrame(boot,columns=["规则","用法","区间","相对配对低波夏普差","95%下界","95%上界"])
    defensive=protection(legs)
    roster=pd.read_parquet(OUT/"月度名单.parquet")
    names=pd.read_csv(OFFICE/"citic_revision_index_coverage.csv").query("level==1").set_index("index_code").name
    roster["行业名单"]=roster["防守行业代码"].apply(lambda s:"、".join(names.loc[s.split("|")].tolist()))
    recent_roster=roster.loc[roster.持有月.between("2024-01","2026-11"),["规则","持有月","行业名单"]].copy()
    recent_roster["行业"]=recent_roster.行业名单.str.split("、")
    counts=recent_roster.explode("行业").groupby(["规则","行业"]).持有月.nunique().rename("入选月数").reset_index()
    counts=counts.sort_values(["规则","入选月数","行业"],ascending=[True,False,True])
    overview=perf.query("成交=='次日收盘' and 区间=='近期'").pivot(index="规则",columns="用法",values="夏普")
    defense_over=defensive.query("区间=='近期完整月' and 比较口径=='全部规则共同有名单'").pivot(
        index="规则",columns="行情",values="相对市场日均超额").add_suffix("日均超额")
    overview=defense_over.join(overview.add_suffix("夏普")).reindex(METHODS).reset_index()
    cover=pd.DataFrame({"首个有效信号":raw.apply(lambda s:s.first_valid_index()),
        "2016年以来有效日":raw.loc["2016":].count(),"2024年以来有效日":raw.loc["2024":].count(),
        "2024年以来有效月":roster[roster.持有月>="2024-01"].groupby("规则").size()}).rename_axis("规则").reset_index()
    returns=pd.DataFrame(raw_net)
    monthly=(1+returns.loc["2016":]).groupby(returns.loc["2016":].index.to_period("M")).prod()-1
    monthly.columns=["｜".join(k) for k in monthly];monthly.index=monthly.index.astype(str)
    notes=[
        ("市场和时间","中证全指；2016-01-04至2026-12-08。篮子防守统计截至最后完整月2026-11；共同有名单的实际交易日评估次月等权篮子。"),
        ("压力与分化","当日指数下跌且不高于截至前日252日收益分布10%分位，当日可比A股超过70%下跌。20日分化=指数与过半个股涨跌相反，平盘股留在分母。另列单日分化。"),
        ("价格","过去252日标准差；低下行贝塔仅用市场下跌日带截距回归；压力日超额高或超额胜率高。压力日不足12天时最多延长至504日，仍不足则不建篮子。"),
        ("换手","以前月末流通市值/收盘估流通股数，成分股成交股数/估算流通股数，按该估算股数×当天参考前收加权。有昨收及零成交记录时保留在分母，缺整条报价则剔除。按前月末冻结中信归属。120日中位数低、或中位绝对偏差/中位数低。"),
        ("放量","换手高于截至前一日60日中位数。放量少跌、放量大跌、缩量少跌按相应现象占历史可比压力日比例从高选；少跌含正超额。放量抗跌含后三日为放量压力日当日超额与随后3日相对净值收益等权排名，仅使用已走完3日的历史事件且至少3次。"),
        ("跨轮","连续交易日的压力归为一轮，至少6个已结束轮次。按整轮相对净值上涨比例、最差一轮相对净值峰谷回撤、或两者百分位均值排名。窗口截断的未完整轮次排除。"),
        ("经营","使用排名日前已首披的连续3份年报；最新报告期距排名日小于2年。各行业取成员中位数，至少5家及当月半数覆盖。盈利为ROE稳定度和盈利年份比例；现金流为经营现金流/资产稳定度和正值年份比例；低负债按负债/资产。只使用已知首披日，历史报表按库内版本，未重建每次重述。"),
        ("分红和金融","3个完整日历年中实际现金除息的年数占比，排除当时未上市股票；2019年开始的分红记录令2023年才有3个完整年度。金融类在合成指标中只用盈利及分红，不计一般企业现金流与杠杆。"),
        ("四组","先按下行β分上下半，再在各半按换手中位数分高低，组内全取（大约7–8个）。其余方案每侧8个，领涨侧与原研究完全相同；两侧可重叠。"),
        ("期货","收盘确认，次日收盘实际合约成交，另测次日开盘；单边3bp。行业换版及篮子中断后按原方法重新预热。独立无信号空仓；牛现役熊挑战者缺信号用现役。配对低波对照在替代信号缺失处同步空仓或回退。"),
        ("不确定性","相对低波的期货净收益用20交易日配对区块抽样2000次，未经多重选法修正。上市日起的决策保持原账本，统计窗单独归一。"),
    ]
    perf.to_csv(OUT/"期货绩效.csv",index=False,encoding="utf-8-sig")
    defensive.to_csv(OUT/"次月篮子表现.csv",index=False,encoding="utf-8-sig")
    with pd.ExcelWriter(OUT/"权益避险行业全方案.xlsx",engine="openpyxl") as writer:
        for sheet,frame in [("近期总览",overview),("次月防守",defensive),("期货绩效",perf),("四组防守",defensive[defensive.规则.isin(QUADS)]),
                            ("有效样本",cover),("配对区间",ci),("月度净收益",monthly.rename_axis("月").reset_index()),
                            ("月度行业名单",roster),("近35月入选频数",counts),("口径",pd.DataFrame(notes,columns=["项目","说明"]))]:
            frame.to_excel(writer,sheet_name=sheet,index=False);ws=writer.sheets[sheet];ws.freeze_panes="C2";ws.auto_filter.ref=ws.dimensions
            for i,col in enumerate(frame,1):
                letter=get_column_letter(i);ws.column_dimensions[letter].width=115 if col in ["说明","防守行业代码","行业名单"] else max(16,len(col)*2+4)
                if col in ["市场日均","篮子日均","相对市场日均超额","跑赢市场比例","相对低波日均超额","算术年化","最大回撤","区间净收益"] or col.endswith("日均超额") or "｜" in col:fmt="0.00%"
                elif pd.api.types.is_float_dtype(frame[col]):fmt="0.000"
                else:continue
                for cell in ws[letter][1:]:cell.number_format=fmt
    print(cover.to_string(index=False))

if __name__=="__main__":main()
