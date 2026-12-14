"""Backtest five public bull/bear or trend conventions as signal selectors on actual IC/IM."""
from pathlib import Path
import numpy as np
import pandas as pd
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff

OUT=Path(__file__).resolve().parent
RUNS=OUT.parent
END='2026-12-08'
PERIODS={'2016年以来':('2016-01-04',END),'2016–2020':('2016-01-04','2020-12-31'),
         '2021–2023':('2021-01-04','2023-12-29'),'2024年以来':('2024-01-02',END)}
RULES=['20%反转','200日均线','250日均线','50/200日均线','月末10月均线']
A,B='牛用挑战者·熊用现役','牛用现役·熊用挑战者'
INC,CHA,QUAD,CTRL='固定现役','固定挑战者','原四象限反切','挑战者缺信号用现役'
ALL='中证全指'
def reversal(px):
    # Undefined until the first observable reversal. Never relabel the earlier peak or trough.
    v=np.full(len(px),np.nan)
    high=low=px.iat[0]
    state=np.nan
    for i,p in enumerate(px):
        if state!=0: high=max(high,p)
        if state!=1: low=min(low,p)
        if state!=0 and p<=high*.8:
            state,low=0.,p
        elif state!=1 and p>=low*1.2:
            state,high=1.,p
        v[i]=state
    return pd.Series(v,index=px.index)
def above(left,right):
    delta=(left-right)
    return np.sign(delta).replace(0,np.nan).ffill().map({1.:1.,-1.:0.})
def regimes(px,month_ends):
    m=px.loc[px.index.isin(month_ends)]
    return pd.DataFrame({RULES[0]:reversal(px),RULES[1]:above(px,px.rolling(200).mean()),
                         RULES[2]:above(px,px.rolling(250).mean()),RULES[3]:above(px.rolling(50).mean(),px.rolling(200).mean()),
                         RULES[4]:above(m,m.rolling(10).mean()).reindex(px.index).ffill()},index=px.index)
def nchg(s):
    return int(s.ne(s.shift()).iloc[1:].sum())

prices=pd.read_parquet(RUNS/'20261210-breadth-index-quadrants/index_closes.parquet').rename(columns={
    '000985.CSI':ALL,'000300.SH':'沪深300','000905.SH':'中证500','000852.SH':'中证1000'})
r3=prices[['沪深300','中证500','中证1000']].pct_change(fill_method=None).mean(axis=1,skipna=False)
r3.iloc[0]=0
prices['三宽基等权']=(1+r3).cumprod()
assert prices.notna().all().all() and prices.index[-1]==pd.Timestamp(END) and prices.index.is_unique and prices.index.is_monotonic_increasing
# Last observed December session is only the 8th; all confirmed month ends lie before it.
ix=prices.index
month_ends=ix[:-1][ix.to_period('M')[:-1]!=ix.to_period('M')[1:]]
assert month_ends[-1]==pd.Timestamp('2026-11-30')
toy=reversal(pd.Series([100.,105.,120.,130.,104.,100.,119.,120.]))
np.testing.assert_allclose(toy,[np.nan,np.nan,1,1,0,0,0,1],equal_nan=True)
original=pd.read_parquet(RUNS/'20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet')
cal=original.index
inc=original['side']['incumbent']; cha=original['side']['252_8_stable']
old=pd.read_parquet(RUNS/'20261210-reversed-regime-futures/daily.parquet')
states={ref:regimes(prices[ref],month_ends).reindex(cal) for ref in prices}
assert states[ALL].loc['2016':].notna().all().all()
for dt in ['2019-05-16','2022-01-31','2024-09-25','2026-11-30','2026-12-02']:
    x=prices[ALL].loc[:dt];pd.testing.assert_frame_equal(regimes(x,month_ends),states[ALL].loc[x.index],check_freq=False)
assert not set(states[ALL][RULES[4]].dropna().loc[lambda s: s.diff().abs().eq(1)].index)-set(month_ends)
joint=(inc.notna() & cha.notna())
targets={'I':inc,'C':cha,'G':cha.combine_first(inc)}
ids={}; routes={}; states_flat={}
for ref,table in states.items():
    for rule,reg in table.items():
        for direction,bull_vote in [(A,1),(B,0)]:
            k=(ref,rule,direction); ident='R'+str(len(ids));ids[k]=ident
            use=reg.eq(bull_vote) & joint
            routes[k]=use; states_flat[k]=reg
            targets[ident]=inc.where(~use,cha)
        both=joint & reg.notna()
        np.testing.assert_array_equal((targets[ids[ref,rule,A]]+targets[ids[ref,rule,B]])[both],(inc+cha)[both])
targets=pd.DataFrame(targets)
market=futures_market(pd.read_csv(RUNS/'20261208-industry-cycle-r2/inputs/contracts.csv.gz',parse_dates=['date']),cal)
net={};cost={}
for k in range(0,targets.shape[1],16):
    batch=targets.iloc[:,k:k+16].reindex(market['index']).fillna(0)
    for name,book in batch_close_ledgers(market,batch,cost_bps=3.).items():
        net[name],cost[name]=book.ret,book.cost_return
net=pd.DataFrame(net);cost=pd.DataFrame(cost)
for key,col in [('I',INC),('C',CHA),('G',CTRL)]:
    np.testing.assert_allclose(net.loc[old.index,key],old['净日收益'][col],atol=1e-12,rtol=0.)
net['Q']=old['净日收益']['分化用现役']; cost['Q']=old['成本']['分化用现役']
quad_targets=old['目标仓位']['分化用现役']
quad_ref=pd.read_parquet(RUNS/'20261210-breadth-index-quadrants/regime_daily.parquet')
quad_is_ch=(~quad_ref['个股多数 × 中证全指'].isin(['多数涨·指数跌','多数跌·指数涨'])) & quad_ref['个股多数 × 中证全指'].notna() & cha.reindex(old.index).notna()
np.testing.assert_array_equal(quad_targets,cha.reindex(old.index).where(quad_is_ch,inc.reindex(old.index)))
label={v:k for k,v in ids.items()}
label.update({'I':('','',INC),'C':('','',CHA),'G':('','',CTRL),'Q':('','',QUAD)})
metrics=[];conditional=[]; last=[]; interval_rows=[]
for win,(a,b) in PERIODS.items():
    w=net.loc[a:b];ds=w.index
    for ident,r in w.items():
        ref,rule,direction=label[ident]
        if ident in ['I','C','G','Q']:
            position=quad_targets.reindex(ds) if ident=='Q' else targets[ident].reindex(ds).fillna(0)
            src=quad_is_ch.reindex(ds) if ident=='Q' else (cha.reindex(ds).notna() if ident=='G' else pd.Series(ident=='C',index=ds))
            regime_changes=np.nan
        else:
            key=(ref,rule,direction); position=targets[ident].reindex(ds).fillna(0); src=routes[key].reindex(ds)
            regime_changes=nchg(states_flat[key].loc[ds])
        changes=nchg(src)
        flips=(position.to_numpy()[1:]*position.to_numpy()[:-1]==-1).sum()
        metrics.append([win,ref,rule,direction,len(r),ann_return(r),sharpe(r),max_drawdown(r),(1+r).prod(),regime_changes,changes,int(flips),ann_return(cost.loc[ds,ident])])
    for rule,reg in states[ALL].items():
        # Only compare earnings attributable to a time when both decisions were observable.
        day_reg=reg.where(joint).shift(2).loc[ds]
        for flag,title in [(1,'牛'),(0,'熊')]:
            days=ds[day_reg.eq(flag)]
            i=net.loc[days,'I'];c=net.loc[days,'C']
            conditional.append([win,rule,title,len(days),sum((inc!=cha).shift(2).reindex(days).eq(True)),1e4*i.mean(),1e4*c.mean(),1e4*(c-i).mean()])
for ref,rules in states.items():
    for rule,s in rules.items():
        z=s.dropna()
        d=z[z.ne(z.shift())].index[-1]
        last.append([ref,rule,'牛' if z.iat[-1]==1 else '熊',d.date(),len(z.loc[d:])])
metrics=pd.DataFrame(metrics,columns=['窗口','判别指数','判法','策略','交易日','算术年化净收益','夏普','最大回撤','期末净值','牛熊变化','信号来源变化','多空翻仓','年化交易成本'])
cond=pd.DataFrame(conditional,columns=['窗口','判法','牛熊','共同有效日','两信号相反日','现役日均bp','挑战者日均bp','挑战者减现役bp'])
latest=pd.DataFrame(last,columns=['判别指数','判法','截至12月8日','确认日期','本段交易日'])
m=metrics[(metrics['判别指数']==ALL)|(metrics['判别指数']=='')]
piv=m[m['判别指数']==ALL].pivot(index=['判法','策略'],columns='窗口',values='夏普')
fixed=m[m['策略'].isin([INC,CHA])].groupby('窗口')['夏普'].max()
early=piv[['2016–2020','2021–2023']].sub(fixed[['2016–2020','2021–2023']],axis=1).min(axis=1).idxmax()
leader=piv['2016年以来'].idxmax()
recent=piv['2024年以来'].idxmax()
print('SELECTIONS early, full, recent',early,leader,recent)
for rule,direction in dict.fromkeys([(RULES[0],A),(RULES[0],B),early,leader,recent]):
    route=ids[ALL,rule,direction]
    for win in ['2016年以来','2024年以来']:
        a,b=PERIODS[win]
        for reference in ['I','C','G','Q']:
            test=paired_block_bootstrap_sharpe_diff(net.loc[a:b,route],net.loc[a:b,reference],block=20,n=4000,seed=1211)
            interval_rows.append([win,rule,direction,label[reference][2],test['diff_sharpe'],test['ci_lo'],test['ci_hi']])
intervals=pd.DataFrame(interval_rows,columns=['窗口','判法','策略','参照','配对夏普差','95%下限','95%上限'])
sources=pd.DataFrame([
    [RULES[0],'牛市自本段最高收盘跌至少20%转熊；熊市自本段最低收盘涨至少20%转牛。初始化从首次可观察阈值确认；绝不回填顶底。','Fidelity','https://www.fidelity.com/learning-center/smart-money/bear-vs-bull-market'],
    [RULES[1],'收盘价高于含当日200日简单均线标为牛，低于为熊。采用价格相对长期均线的简化技术趋势代理。','Charles Schwab','https://www.schwab.com/learn/story/understanding-simple-moving-average-crossovers'],
    [RULES[2],'收盘价高于250日简单均线标为牛，低于为熊。','华泰证券均线投教材料','https://htscweb.s3.cn-north-1.amazonaws.com.cn/tzzjy/tyj-junxian.pdf'],
    [RULES[3],'50日简单均线在200日简单均线上方为牛，下方为熊。','FactSet','https://insight.factset.com/are-golden-and-death-crosses-a-good-bet'],
    [RULES[4],'月末最后交易日收盘价高于含本月在内的10个月末收盘简单均线为牛，低于为熊，之后保持到下次月末。','Meb Faber','https://mebfaber.com/2017/12/13/episode-86-quantitative-approach-tactical-asset-allocation/'],
],columns=['判法','可执行定义','出处','网址'])
notes=pd.DataFrame([
    ('对象','现役为四对成长/价值等权多空，挑战者为中信一级过去252日领涨8对低波8。牛熊仅用于选择信号来源，选中后仍按该信号自身决定多空。'),
    ('价格与预热','指数价格2014-01-02起预热，主判别为中证全指。交叉验证沪深300、中证500、中证1000及三宽基每日等权。均线相等沿用前态。'),
    ('执行','T日收盘确认状态，T+1收盘成交，T+2收盘首段持仓盈亏。真实IC/IM合约与换月，单边3bp；输入缺失时用现役，固定挑战者遇信号缺失空仓。'),
    ('区间','本次比较各窗单独归一并包含全部交易日。牛熊条件归因排除当时任何一条信号不可用的日期。换源与翻仓按窗内相邻决策日计。'),
    ('参照','四象限为上一轮原参数反向切换（20日、50%、零门槛、单日确认）；另列与切换策略相同缺数回退的固定挑战者。'),
    ('选取','五种规则固定，两个方向都测。早期选择取前两窗相对较强固定策略夏普差的最小值最大者。报告的区间未经多个规则筛选校正，2024年以来已用于形成行业挑战者。'),
],columns=['项目','说明'])
dates=net.loc['2016':END].index
main_daily=pd.concat({'牛熊状态':states[ALL].reindex(dates),'净日收益':net.loc[dates,[*['I','C','G','Q'],*[ids[ALL,r,d] for r in RULES for d in [A,B]]]].rename(columns={v:(k[1]+' '+k[2]).strip() for v,k in label.items()})},axis=1)
main_daily.to_parquet(OUT/'主指数逐日.parquet')
metrics.to_csv(OUT/'牛熊绩效.csv',index=False,encoding='utf-8-sig')
from openpyxl.utils import get_column_letter
selection=pd.DataFrame([['仅早期选取',*early],['全期事后第一',*leader],['近期事后第一',*recent]],columns=['选择口径','判法','策略'])
with pd.ExcelWriter(OUT/'牛熊切换期货回测.xlsx',engine='openpyxl') as writer:
    for name,frame in [('主指数结果',m),('定义与出处',sources),('执行口径',notes),('牛熊内相对收益',cond),('其他市场指数',metrics),('固定规则配对区间',intervals),('分窗选择',selection),('样本末状态',latest),('主指数逐日',main_daily.set_axis([b if a=='牛熊状态' else b+'净收益' for a,b in main_daily.columns],axis=1).reset_index())]:
        frame.to_excel(writer,sheet_name=name,index=False);ws=writer.sheets[name]
        ws.freeze_panes='B2';ws.auto_filter.ref=ws.dimensions
        for j,col in enumerate(frame.columns,1):
            ws.column_dimensions[get_column_letter(j)].width=95 if col in ['说明','可执行定义','网址'] else max(16,min(38,len(col)*2+3))
            if pd.api.types.is_float_dtype(frame[col]):
                fmt='0.00%' if col in ['算术年化净收益','最大回撤','年化交易成本'] or col.endswith('净收益') else '0.00'
                for row in ws.iter_rows(min_row=2,min_col=j,max_col=j):row[0].number_format=fmt
print('PRIMARY\n',m[m['窗口'].isin(['2016年以来','2024年以来'])][['窗口','判法','策略','夏普','最大回撤','牛熊变化','信号来源变化','多空翻仓','期末净值']].round(3).to_string(index=False))
print(latest[latest['判别指数']==ALL].to_string(index=False))
