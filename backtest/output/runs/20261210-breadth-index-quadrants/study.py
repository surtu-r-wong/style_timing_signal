"""Direction of a stock/industry majority crossed with direction of a broad-market index."""
from pathlib import Path
import numpy as np
import pandas as pd
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.paired_bootstrap import moving_block_indices, paired_block_bootstrap_sharpe_diff

OUT=Path(__file__).resolve().parent
RUNS=OUT.parent
BASE=RUNS/'20261208-industry-cycle-r2/inputs'
HIER=RUNS/'20261209-industry-hierarchy-backtest'
PANELS=RUNS/'20261209-industry-hierarchy-returns'
END='2026-12-08'
WINDOWS={'2016年以来':('2016-01-04',END),'2024年以来':('2024-01-02',END),'2016–2020':('2016-01-04','2020-12-31'),'2021–2023':('2021-01-04','2023-12-29')}
INC,CHA='现役','挑战者'
BROAD='中证全指'
REGIMES=['普涨','普跌','多数跌·指数涨','多数涨·指数跌','无绝对多数或指数持平']
HORIZONS=[1,5,20]
BOOK=pd.read_parquet(HIER/'daily/futures-CITIC_L1.parquet')
cal=BOOK.index
side_inc=BOOK['side']['incumbent']
side_cha=BOOK['side']['252_8_stable']
paired=(side_inc.notna() & side_cha.notna()).shift(2,fill_value=False)
prices=pd.read_parquet(OUT/'index_closes.parquet')
breadth=pd.read_parquet(OUT/'stock_breadth.parquet')
assert prices.index.equals(breadth.index)
panels=[pd.read_parquet(PANELS/f'CITIC_L1-{e}.parquet') for e in (2013,2020)]
px=prices.rename(columns={'000985.CSI':BROAD,'000300.SH':'沪深300','000905.SH':'中证500','000852.SH':'中证1000'})
day=px.pct_change(fill_method=None)
BASKETS={'三宽基等权':[1/3,1/3,1/3],'三宽基5:3:2':[.5,.3,.2],'500/1000各半':[0,.5,.5]}
legs=['沪深300','中证500','中证1000']
for label,weights in BASKETS.items():
    day[label]=day[legs].mul(weights,axis=1).sum(axis=1,min_count=3)
day['可比个股每日等权']=breadth['每日个股等权收益']  # equal-weight active stocks, a comparator, not a published index
refs=list(day.columns)
def sign_from_counts(up,down,n):
    result=pd.Series(0.,index=n.index)
    result.loc[2*up>n]=1.
    result.loc[2*down>n]=-1.
    return result.where(n.gt(0)).reindex(cal)
def classify(majority,total):
    state=pd.Series(pd.NA,index=cal,dtype='string')
    ok=majority.notna() & total.notna()
    state.loc[ok]=REGIMES[4]
    rises=total>1e-12
    falls=total < -1e-12
    for condition,regime in [(majority.eq(1)&rises,0),(majority.eq(-1)&falls,1),(majority.eq(-1)&rises,2),(majority.eq(1)&falls,3)]:
        state.loc[ok & condition]=REGIMES[regime]
    return state
features={}
states={}
scores={}
for h in HORIZONS:
    regions=pd.DataFrame(index=cal)
    for method,which in [('个股','端点'),('个股连续成交','连续')]:
        prefix=which+str(h)
        n=breadth[prefix+'_可比']
        regions[method]=sign_from_counts(breadth[prefix+'_上涨'],breadth[prefix+'_下跌'],n)
    inds=[]
    for ret in panels:
        logret=np.log1p(ret).rolling(h).sum()
        ok=logret.notna().all(axis=1)
        num=logret.notna().sum(axis=1)
        inds.append(sign_from_counts((logret>1e-12).sum(axis=1),(logret< -1e-12).sum(axis=1),num).loc[ret.index].where(ok))
    regions['行业']=pd.concat(inds).reindex(cal)
    cumulative=np.expm1(np.log1p(day).rolling(h,min_periods=h).sum()).reindex(cal)
    np.testing.assert_allclose(cumulative[BROAD].loc['2016':],px[BROAD].pct_change(h,fill_method=None).loc['2016':],atol=1e-12)
    features[h]=(regions,cumulative)
    for pop in regions:
        for ref in refs:
            state=classify(regions[pop],cumulative[ref])
            states[h,pop,ref]=state
            if pop=='个股' or h==20 and (pop=='行业' or ref==BROAD):
                use=state.isin(REGIMES[2:4]) & side_cha.notna()
                scores[(h,pop,ref,'两种分化')]=side_inc.where(~use,side_cha)
    if h==20:
        for direction in REGIMES[2:4]:
            use=states[h,'个股',BROAD].eq(direction).fillna(False) & side_cha.notna()
            scores[(h,'个股',BROAD,direction)]=side_inc.where(~use,side_cha)

quotes=pd.read_csv(BASE/'contracts.csv.gz',parse_dates=['date'])
market=futures_market(quotes,cal)
targets=pd.DataFrame({'i':side_inc,'c':side_cha})
keys={k:'s'+str(i) for i,k in enumerate(scores)}
targets=pd.concat([targets,pd.DataFrame({keys[k]:v for k,v in scores.items()})],axis=1)
net={}
for i in range(0,len(targets.columns),16):
    books=batch_close_ledgers(market,targets.iloc[:,i:i+16].reindex(market['index']).fillna(0))
    net.update({k:v.ret for k,v in books.items()})
net=pd.DataFrame(net).reindex(cal)
for k,col in [('i','incumbent'),('c','252_8_stable')]:
    ds=market['index']
    np.testing.assert_allclose(net.loc[ds,k],BOOK.loc[ds,('net',col)],rtol=0,atol=1e-12)
diff=(net.c-net.i)*10000
different=side_inc.ne(side_cha).shift(2,fill_value=False)
perf=[]
inverse={v:k for k,v in keys.items()}
reg_rows=[]; bench_rows=[]; compact=[]; ci_rows=[]; attribution=[]; concentration=[]
def masks(state):
    return [state.eq(name).fillna(False).to_numpy(dtype=bool) for name in REGIMES]
def descriptive(x,mask):
    return float(x[mask].mean()) if mask.any() else np.nan
for window,(a,b) in WINDOWS.items():
    ds=net.loc[a:b].index
    e=paired.loc[ds]
    daily=diff.loc[ds].to_numpy()
    ind=net.i.loc[ds].to_numpy()*10000
    cha=net.c.loc[ds].to_numpy()*10000
    for key,r in net.loc[ds].items():
        h,pop,ref,policy=inverse.get(key,(0,'','',{'i':INC,'c':CHA}.get(key)))
        perf.append([window,h,pop,ref,policy,len(r),ann_return(r),sharpe(r),max_drawdown(r),(1+r).prod()])
    for (h,pop,ref),s in states.items():
        st=s.shift(2).loc[ds].where(e)
        m=masks(st)
        assert sum(x.sum() for x in m)==st.count()
        assert np.isclose(sum(daily[x].sum() for x in m),daily[st.notna()].sum())
        mixed=m[2]|m[3]
        broad=m[0]|m[1]
        for nm,x in zip(REGIMES,m):
            reg_rows.append([window,h,pop,ref,nm,x.sum(),(x&different.loc[ds].to_numpy()).sum(),descriptive(ind,x),descriptive(cha,x),descriptive(daily,x)])
        dm=descriptive(daily,mixed);db=descriptive(daily,broad)
        compact.append([window,h,pop,ref,st.count(),m[2].sum(),m[3].sum(),dm,broad.sum(),db,dm-db])
        if pop=='个股':
            base_state=states[h,pop,BROAD].shift(2).loc[ds].where(e)
            both=base_state.notna() & st.notna()
            raw=features[h][1].shift(2).loc[ds] # same dates as classification
            bench_rows.append([window,h,ref,both.sum(),(st[both]==base_state[both]).mean(),raw[ref][both].corr(raw[BROAD][both]),(st[both].isin(REGIMES[2:4])).mean()])
        if h!=20 or pop!='个股' or ref!=BROAD: continue
        for name,x in zip(REGIMES,m):
            ix=ds[x & different.loc[ds].to_numpy()]
            part=diff.loc[ix].sort_values(ascending=False)
            concentration.append([window,name,len(ix),part.sum(),part.head(3).sum(),part.tail(3).sum()])
        v=np.column_stack([*m[:4],mixed,broad]).astype(float)
        wgt=v*daily[:,None]
        rng=np.random.default_rng(1211)
        draws=[]
        for batch in range(20):
            ix=moving_block_indices(len(ds),20,200,rng)
            n=v[ix].sum(axis=1)
            sm=wgt[ix].sum(axis=1)
            avg=np.divide(sm,n,out=np.full(n.shape,np.nan),where=n>0)
            draws.append(np.column_stack([avg,avg[:,4]-avg[:,5]]))
        draws=np.vstack(draws)
        estimates=[*[descriptive(daily,x) for x in m[:4]],dm,db,dm-db]
        for j,nm in enumerate([*REGIMES[:4],'两种分化','两种同向','分化减同向']):
            lo,hi=np.nanquantile(draws[:,j],[.025,.975])
            ci_rows.append([window,nm,estimates[j],lo,hi,np.isfinite(draws[:,j]).sum()])
        at=s.loc[ds].where(e)
        for nm,x in zip(REGIMES,masks(at)):
            attribution.append([window,nm,x.sum(),descriptive(daily,x)])
perf=pd.DataFrame(perf,columns=['区间','回看日','多数口径','总体口径','规则','交易日','年化净收益','夏普','最大回撤','期末净值'])
groups=pd.DataFrame(reg_rows,columns=['区间','回看日','多数口径','总体口径','状态','天数','期货方向相异天数','现役日均bp','挑战者日均bp','挑战者减现役bp'])
summary=pd.DataFrame(compact,columns=['区间','回看日','多数口径','总体口径','共同有效日','多数跌指数涨天数','多数涨指数跌天数','分化日均差bp','同向天数','同向日均差bp','分化减同向bp'])
bench=pd.DataFrame(bench_rows,columns=['区间','回看日','总体口径','共同有效日','与中证全指分类一致率','与中证全指区间收益相关','分化占比'])
ci=pd.DataFrame(ci_rows,columns=['区间','比较','日均差bp','95%下限','95%上限','有效抽样'])
attr=pd.DataFrame(attribution,columns=['区间','同日事后状态','天数','挑战者减现役bp'])
conc=pd.DataFrame(concentration,columns=['区间','状态','分歧日','分歧日算术合计差bp','最高3日贡献bp','最低3日贡献bp'])
switch=keys[20,'个股',BROAD,'两种分化']
switch_ci=[]
for w,(a,b) in WINDOWS.items():
    d=paired_block_bootstrap_sharpe_diff(net.loc[a:b,switch],net.loc[a:b,'i'],block=20,n=4000,seed=1211)
    switch_ci.append([w,d['diff_sharpe'],d['ci_lo'],d['ci_hi']])
switch_ci=pd.DataFrame(switch_ci,columns=['区间','切换减现役夏普','95%下限','95%上限'])
old=pd.read_parquet(RUNS/'20261210-industry-regime-futures/daily.parquet')['当期状态'].reindex(cal)
cmp=[]
old_new=[]
for w,(a,b) in WINDOWS.items():
    ds=net.loc[a:b].index
    active=paired.reindex(ds)
    ps=states[20,'个股',BROAD].shift(2).reindex(ds).where(active)
    ss=states[20,'行业',BROAD].shift(2).reindex(ds).where(active)
    cs=states[20,'个股连续成交',BROAD].shift(2).reindex(ds).where(active)
    os=old.shift(2).reindex(ds).where(active)
    for name,x in [('行业多数',ss),('个股连续成交',cs)]:
        ok=ps.notna() & x.notna()
        cmp.append([w,name,ok.sum(),(ps[ok]==x[ok]).mean()])
    for name,x in [('个股多数',ps),('行业多数',ss)]:
        counts=pd.crosstab(os,x)
        for prior in counts.index:
            for new in counts.columns:
                old_new.append([w,name,prior,new,int(counts.loc[prior,new])])
cmp=pd.DataFrame(cmp,columns=['区间','对照','可比日','与个股端点口径分类一致率'])
old_new=pd.DataFrame(old_new,columns=['区间','多数口径','原七成规则','新规则','天数'])
table=features[20][1].add_suffix('_20日收益').copy()
table=pd.concat([table,breadth[['端点20_可比','端点20_上涨','端点20_下跌']].reindex(cal),features[20][0].add_suffix('_多数方向')],axis=1)
for ref in refs:
    table['个股多数 × '+ref]=states[20,'个股',ref]
table['行业多数 × 全指']=states[20,'行业',BROAD]
table['旧七成及分散度分类']=old
table['当日盈亏对应新主分类']=states[20,'个股',BROAD].shift(2)
table['归因两策略均可用']=paired
table['新旧双方近似同日比较可用']=old.shift(2).notna() & paired
table['现役收盘决策']=side_inc
table['挑战者收盘决策']=side_cha
table['切换收盘决策']=scores[20,'个股',BROAD,'两种分化']
for k,col in [('i','现役'),('c','挑战者'),(switch,'切换')]:
    table[col+'扣费收益']=net[k]
table=table.loc['2016':END]
table.index.name='日期'
table.to_parquet(OUT/'regime_daily.parquet')
note=pd.DataFrame([
('基准','主检验预先用中证全指 000985.CSI 表示全市场价格方向，未按择时业绩选指数。其余指数检验对市值结构的敏感性。'),
('个股多数','历史沪深北A股，按当期有成交和有效参考前收盘报价筛选。要求窗口两端有交易；内部停牌沿用最近估值，复牌收益计入。严格超过全部可比数的一半；平盘留在分母，无绝对多数单列。另算窗口内每日均成交的样本。'),
('行情方向','过去20个交易日个股参考前收盘口径连乘，指数同窗价格涨跌。收益为零单列；行业多数用当期中信一级（旧26、新30）。同涨、同跌、多数跌指数涨、多数涨指数跌四类互斥。'),
('综合指数','300、500、1000每日等权；另一组合按50%、30%、20%每日再平衡；500和1000单独每日各半。可比个股等权为研究构造，对每日两端均有交易的股票日收益取均值后连乘。'),
('执行','T收盘状态配T收盘两套方向。T+1收盘成交，从T+2收盘计首段损益。归因仅取当时有两套有效决策且状态可算的交易日；账户保留完整日历，分化用挑战者、同向与未决用现役，信号缺失回退现役。'),
('历史与反复比较','截至2026-12-08。历史快照事后回放。2024年以来用于挑选当前中信一级挑战者；两方向、广度、宽基和时间窗的拆分都是研究性对照，区间未做多重比较修正。'),
('统计','1 bp=0.01%。条件表按独立运行策略的同日净收益求配对差；切换先合成每日目标仓位，再以IC/IM实际合约、单边3bp及换月费用重新核算。20日配对连续块抽样4000次。'),
],columns=['项目','说明'])
central=groups[(groups['回看日']==20)&(groups['多数口径']=='个股')&(groups['总体口径']==BROAD)]
central_perf=perf[(perf['规则'].isin([INC,CHA]))|((perf['回看日']==20)&(perf['多数口径']=='个股')&(perf['总体口径']==BROAD))]
primary_summ=summary[(summary['回看日']==20)&(summary['多数口径']=='个股')]
main_comp=primary_summ.merge(bench[bench['回看日']==20],on=['区间','回看日','总体口径','共同有效日'],validate='one_to_one').merge(perf[(perf['回看日']==20)&(perf['多数口径']=='个股')&(perf['规则']=='两种分化')][['区间','总体口径','夏普','最大回撤']],on=['区间','总体口径'],validate='one_to_one')
cert=ci[ci['比较'].eq('分化减同向')]
primary_summ.to_csv(OUT/'benchmark_comparison.csv',index=False,encoding='utf-8-sig')
central.to_csv(OUT/'quadrant_returns.csv',index=False,encoding='utf-8-sig')
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.dates import MonthLocator, DateFormatter
plt.rcParams.update({'font.family':font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),'axes.unicode_minus':False,'axes.spines.right':False,'axes.spines.top':False,'font.size':11})
fig,(ax,bx)=plt.subplots(1,2,figsize=(14,5.8),gridspec_kw={'width_ratios':[1,1.25]})
fig.subplots_adjust(left=.117,right=.973,bottom=.246,top=.726,wspace=.30)
fig.text(.072,.924,'多数股票与总体指数方向相反时，行业信号是否占优？',fontsize=21,weight='bold',color='#193842')
fig.text(.073,.846,'个股按家数计票，中证全指衡量总体方向　｜　过去 20 个交易日　｜　截至 2026-12-08',fontsize=12,color='#465e66')
ax.set_title('挑战者减现役：按事前可见状态分组',loc='left',fontsize=14,pad=12)
for i,(w,c) in enumerate([('2016年以来','#34516b'),('2024年以来','#b05830')]):
    q=ci[ci['区间']==w].set_index('比较').reindex(REGIMES[:4])
    y=np.arange(4)+(i-.5)*.2
    ax.hlines(y,q['95%下限'],q['95%上限'],color=c,lw=1.6)
    ax.scatter(q['日均差bp'],y,s=32,color=c,label=w)
ax.set_yticks(range(4),REGIMES[:4]);ax.set_ylim(3.55,-.55)
ax.axvline(0,lw=1,ls='--',color='#788b8f');ax.grid(axis='x',alpha=.16)
ax.set_xlabel('日均净收益差（基点）');ax.legend(loc='upper center',bbox_to_anchor=(.53,-.205),ncol=2,frameon=False,fontsize=10)
bx.set_title('两种分化均用挑战者的切换净值',loc='left',fontsize=14,pad=12)
r=net.loc['2024':END,['i','c',switch]]
n=(1+r).cumprod();n=pd.concat([pd.DataFrame(1.,index=[pd.Timestamp('2023-12-29')],columns=n.columns),n])
for k,label,color in [('i',INC,'#263e53'),('c',CHA,'#b05830'),(switch,'按状态切换','#12796a')]:
    bx.plot(n.index,n[k],color=color,lw=1.6,label=f'{label}  {n[k].iat[-1]:.2f}')
bx.set_ylabel('扣费净值');bx.set_xlim(n.index[0],n.index[-1]+pd.Timedelta(days=8));bx.grid(axis='y',alpha=.18)
bx.xaxis.set_major_locator(MonthLocator(bymonth=[1,7]));bx.xaxis.set_major_formatter(DateFormatter('%Y-%m'))
bx.tick_params(axis='x',labelsize=9);bx.legend(loc='upper center',bbox_to_anchor=(.53,-.205),ncol=3,frameon=False,fontsize=9,columnspacing=.8)
fig.text(.073,.043,'左图线段为 20 日配对分块抽样的 95% 区间。右图自 2024-01-02 从 1 起算；收盘判定，次日收盘成交。',fontsize=10,color='#465e66')
fig.savefig(OUT/'多数与总体方向_期货.png',dpi=148)
plt.close(fig)
from openpyxl.utils import get_column_letter
with pd.ExcelWriter(OUT/'多数与总体方向_期货回测.xlsx',engine='openpyxl') as wr:
    tabs=[('口径',note),('主口径四类',central),('总体基准比较',main_comp),('主策略绩效',central_perf),('区间估计',ci),('切换夏普区间',switch_ci),('个股行业一致率',cmp),('旧新口径变动',old_new),('对照与时间窗',summary),('所有分组明细',groups),('全部切换绩效',perf),('同日事后归因',attr),('仓位分歧与集中度',conc),('逐日',table.reset_index())]
    for name,tab in tabs:
        tab.to_excel(wr,sheet_name=name,index=False)
        ws=wr.sheets[name];ws.freeze_panes='B2'; ws.auto_filter.ref=ws.dimensions
        for j,col in enumerate(tab.columns,1):
            ws.column_dimensions[get_column_letter(j)].width=105 if col=='说明' else max(14,min(35,len(col)*2+3))
            if pd.api.types.is_float_dtype(tab[col]):
                fmt='0.00%' if (col.endswith('收益') or col in ['最大回撤','分化占比'] or col.endswith('一致率')) else '0.00'
                for row in ws.iter_rows(min_row=2,min_col=j,max_col=j): row[0].number_format=fmt
for title,tab in [('QUADS',central),('INDICES',main_comp),('SPLITS',cert),('STRATEGIES',central_perf),('SWITCHCI',switch_ci),('POPULATION',cmp)]:
    print(title,flush=True)
    print(tab[tab['区间'].isin(['2016年以来','2024年以来'])].round(3).to_string(index=False),flush=True)
