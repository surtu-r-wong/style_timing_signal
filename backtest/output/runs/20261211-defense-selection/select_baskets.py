from pathlib import Path
import numpy as np
import pandas as pd
from backtest.industry_hierarchy_cycle import available_scores
from backtest.industry_hierarchy_inputs import OFFICE

OUT=Path(__file__).resolve().parent
RUNS=OUT.parent
LOW="价格低波"
QUADS=["低β低换手","低β高换手","高β低换手","高β高换手"]
FIN=["盈利稳定","经营现金流稳定","低负债","三年分红连续","经营三项","经营含分红"]
FLOW=["低换手","换手稳定","放量少跌","放量大跌对照","缩量少跌","放量抗跌含后三日"]
EP=["跨轮胜率","最差轮相对回撤","跨轮综合"]
PRICE=[LOW,"低下行贝塔","压力日平均超额","压力日超额胜率"]
METHODS=PRICE+FLOW+EP+FIN+QUADS


def climate():
    base=RUNS/"20261210-breadth-index-quadrants"
    px=pd.read_parquet(base/"index_closes.parquet")["000985.CSI"]
    m=px.pct_change(fill_method=None)
    b=pd.read_parquet(base/"stock_breadth.parquet")
    stress=(m<0)&(m<=m.shift().rolling(252).quantile(.1))&(b["端点1_下跌"]/b["端点1_可比"]>.7)
    def divergent(n):
        r=px.pct_change(n,fill_method=None)
        return ((r>0)&(2*b[f"端点{n}_下跌"]>b[f"端点{n}_可比"]))|((r<0)&(2*b[f"端点{n}_上涨"]>b[f"端点{n}_可比"]))
    return pd.DataFrame({"市场":m,"压力日":stress,"20日分化":divergent(20),"单日分化":divergent(1),"市场下跌":m<0})


def financials():
    membership=pd.read_parquet(OUT/"月末行业.parquet")
    caps=pd.read_parquet(RUNS/"20261211-stock-cycle/inputs/月末流通市值.parquet")
    raw=pd.read_parquet(OUT/"首披年报.parquet").sort_values(["code","end"])
    assert not raw.duplicated(["code","end"]).any()
    div=pd.read_parquet(OUT/"现金除息.parquet")
    paid=div.assign(y=div.date.dt.year,v=1).pivot_table(index="stock",columns="y",values="v",aggfunc="max")
    raw["roe"]=raw.earn/raw.equity.where(raw.equity>0)
    raw["cf"]=raw.cfo/raw.assets.where(raw.assets>0)
    raw["lev"]=1-raw.equity/raw.assets.where(raw.assets>0)
    rg=raw.groupby("code",sort=False)
    contiguous=rg.end.shift(2).dt.year.eq(raw.end.dt.year-2)
    for field in ["roe","cf"]:
        raw[field+"_sd"]=rg[field].transform(lambda x:x.rolling(3).std()).where(contiguous)
        raw[field+"_pos"]=raw[field].gt(0).where(raw[field].notna()).astype(float).groupby(raw.code).transform(
            lambda x:x.rolling(3).mean()).where(contiguous)
    # All 3 annual reports must already have been released.
    raw["known3"]=pd.to_datetime(rg.known.transform(lambda s:s.astype("int64").rolling(3).max()),unit="ns").where(contiguous)
    raw=raw.dropna(subset=["known3"])
    results=[]
    for day, cap in caps.iterrows():
        active=cap.dropna().index
        industry=membership.loc[day].reindex(active).dropna()
        ready=raw[raw.known3.lt(day)&raw.end.gt(day-pd.DateOffset(years=2))]
        obs=ready.drop_duplicates("code",keep="last").set_index("code").reindex(industry.index)
        yr=day.year
        if yr>=2023:
            # Only firms already in the stock universe before the three evaluated calendar years.
            before=caps.loc[:str(yr-4)]
            if len(before):
                survivors=before.iloc[-1].dropna().index
                obs["div"]=paid.reindex(index=obs.index,columns=list(range(yr-3,yr))).fillna(0).mean(axis=1).where(obs.index.isin(survivors))
        if "div" not in obs: obs["div"]=np.nan
        fields=["roe_sd","roe_pos","cf_sd","cf_pos","lev","div"]
        counts=obs[fields].groupby(industry).count()
        values=obs[fields].groupby(industry).median().where(counts.ge(5)&counts.div(industry.value_counts(),axis=0).ge(.5))
        pct=lambda x:x.rank(pct=True)
        scores=pd.DataFrame(index=values.index)
        scores[FIN[0]]=(pct(-values.roe_sd)+pct(values.roe_pos))/2
        financial=values.index.isin(["银行","非银行金融","综合金融"])
        scores[FIN[1]]=(pct(-values.cf_sd.mask(financial))+pct(values.cf_pos.mask(financial)))/2
        scores[FIN[2]]=pct(-values.lev.mask(financial))
        scores[FIN[3]]=pct(values["div"])
        # Financials use earnings and, when tested, dividends. For other sectors require every component.
        for n,label in [(3,FIN[4]),(4,FIN[5])]:
            fields=FIN[:n]
            scores[label]=scores[fields].mean(axis=1,skipna=False)
            banking=[FIN[0],FIN[3]] if n==4 else [FIN[0]]
            scores.loc[financial,label]=scores.loc[financial,banking].mean(axis=1,skipna=False)
        results.append(scores.assign(date=day).rename_axis("行业").reset_index())
    return pd.concat(results).set_index(["date","行业"])


def select():
    env=climate()
    q=financials()
    q.to_parquet(OUT/"经营分项排名.parquet")
    turnover=pd.read_parquet(OUT/"行业日换手.parquet")
    mapping=pd.read_csv(OFFICE/"citic_revision_index_coverage.csv").query("level==1").set_index("name").index_code.to_dict()
    turns=turnover.rename(columns=mapping)
    ro=pd.read_parquet(RUNS/"20261209-industry-hierarchy-backtest/rosters/CITIC_L1.parquet").query("lookback==252 and n==8").set_index("first_return")
    legs=[]; scores=[]; lists=[]
    for edition in ["2013","2020"]:
        ret=pd.read_parquet(RUNS/f"20261209-industry-hierarchy-returns/CITIC_L1-{edition}.parquet").sort_index(axis=1)
        idx=ret.index
        m=env["市场"].reindex(idx)
        st=env["压力日"].reindex(idx).fillna(False).astype(bool)
        excess=ret.sub(m,axis=0)
        rel_nav=(1+ret).div(1+m,axis=0)
        future3=rel_nav.rolling(3).apply(np.prod,raw=True).shift(-3)-1
        tr=turns.reindex(index=idx,columns=ret.columns)
        ratio=tr/tr.shift().rolling(60,min_periods=48).median()
        frames={k:pd.DataFrame(np.nan,index=idx,columns=["top","stable"]) for k in METHODS}
        for month,days in idx.to_series().groupby(idx.to_period("M")):
            i=idx.get_loc(days.iat[0])
            if i<252 or days.iat[0] not in ro.index: continue
            end=idx[i-1]
            r=ret.iloc[i-252:i].dropna(axis=1)
            cols=r.columns
            if len(cols)<16: continue
            rr=ro.loc[days.iat[0]]
            top=rr.top.split("|")
            ranks={LOW:-r.std()}
            bench=m.reindex(r.index)
            down=bench<0
            beta=r.loc[down].apply(lambda s:s.cov(bench[down]))/bench[down].var()
            if down.sum()>=40: ranks["低下行贝塔"]=-beta
            w=tr.iloc[max(0,i-120):i][cols]
            med=w.median().where(w.count()>=100)
            ranks["低换手"]=-med
            ranks["换手稳定"]=-w.sub(med).abs().median()/med.where(med>0)
            # Extend the lookback only when the latest year has fewer than 12 pressure dates.
            start=i-252
            if st.iloc[start:i].sum()<12: start=max(0,i-504)
            risk=st.iloc[start:i]
            shock=risk[risk].index
            if len(shock)>=12:
                ex=excess.loc[shock,cols]
                nobs=ex.count()
                ranks[PRICE[2]]=ex.mean().where(nobs>=12)
                ranks[PRICE[3]]=ex.gt(0).sum().div(nobs).where(nobs>=12)
                rx=ratio.loc[shock,cols]
                known=rx.notna()&ex.notna()
                high=rx.gt(1)&known
                low=rx.le(1)&known
                base=known.sum().where(known.sum()>=12)
                for name,mask in [(FLOW[2],high&(ex>0)),(FLOW[3],high&(ex<0)),(FLOW[4],low&(ex>0))]:
                    ranks[name]=mask.sum()/base
                mature=shock[shock<=idx[i-4]]
                highm=high.loc[mature]
                afterward=future3.loc[mature,cols].where(highm)
                current=ex.loc[mature].where(highm & afterward.notna())
                ranks[FLOW[5]]=(current.mean().rank(pct=True)+afterward.mean().rank(pct=True)).where(afterward.count()>=3)
                # Exclude incomplete runs at either boundary. Count each completed run once.
                groups=risk.ne(risk.shift()).cumsum()
                wins=[];worst=[]
                for _,section in risk[risk].groupby(groups[risk]):
                    ds=section.index
                    if ds[-1]==end or (ds[0]==risk.index[0] and start>0 and st.iloc[start-1]): continue
                    z=rel_nav.loc[ds,cols].cumprod(skipna=False)
                    wins.append(z.iloc[-1].gt(1).where(z.iloc[-1].notna()).astype(float))
                    worst.append((z/z.cummax().clip(lower=1)-1).min().where(z.iloc[-1].notna()))
                if len(wins)>=6:
                    v=pd.DataFrame(wins)
                    ranks[EP[0]]=v.mean().where(v.count()>=6)
                    ranks[EP[1]]=pd.DataFrame(worst).min().where(v.count()>=6)
                    ranks[EP[2]]=(ranks[EP[0]].rank(pct=True)+ranks[EP[1]].rank(pct=True))/2
            if end in q.index.get_level_values(0):
                f=q.loc[end].rename(index=mapping).reindex(cols)
                ranks.update({key:f[key] for key in FIN})
            picks={k:s.dropna().sort_values(ascending=False,kind="stable").head(8).index.tolist()
                   for k,s in ranks.items() if s.notna().sum()>=8}
            assert set(picks[LOW])==set(rr.stable.split("|"))
            cross=pd.concat([beta.rename("b"),med.rename("t")],axis=1).dropna().sort_values("b",kind="stable")
            if len(cross)>=16 and "低下行贝塔" in ranks:
                cut=len(cross)//2
                for j,grp in enumerate([cross.iloc[:cut],cross.iloc[cut:]]):
                    ids=grp.t.sort_values(kind="stable").index
                    for k,sl in enumerate([ids[:len(ids)//2],ids[len(ids)//2:]]):picks[QUADS[2*j+k]]=list(sl)
            for key,group in picks.items():
                vals=ret.loc[days]
                frames[key].loc[days,"top"]=vals[top].mean(axis=1,skipna=False)
                frames[key].loc[days,"stable"]=vals[group].mean(axis=1,skipna=False)
                lists.append([str(month),end,key,len(group),"|".join(group)])
        s={}
        for key,frame in frames.items():
            vals=available_scores(frame,"stable")
            if "futures" in vals:s[key]=vals["futures"]
        scores.append(pd.DataFrame(s).reindex(idx))
        legs.append(pd.DataFrame({k:f.stable for k,f in frames.items()}))
    sig=pd.concat(scores).sort_index()
    sig.to_parquet(OUT/"因子.parquet");pd.concat(legs).sort_index().to_parquet(OUT/"篮子日收益.parquet")
    pd.DataFrame(lists,columns=["持有月","排名日","规则","行业数","防守行业代码"]).to_parquet(OUT/"月度名单.parquet",index=False)
    print("observations",sig.loc["2016":].count().to_dict(),flush=True)

if __name__=="__main__":select()
