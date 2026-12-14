"""Reverse the two fixed signals in the frozen stock-breadth by market-direction experiment."""
from pathlib import Path
import numpy as np
import pandas as pd
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff

out=Path(__file__).resolve().parent
runs=out.parent
past=runs/'20261210-breadth-index-quadrants'
orig=pd.read_parquet(runs/'20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet')
prior=pd.read_parquet(past/'regime_daily.parquet')
cal=orig.index
inc,cha=orig['side']['incumbent'],orig['side']['252_8_stable']
px=pd.read_parquet(past/'index_closes.parquet')
pop=pd.read_parquet(past/'stock_breadth.parquet')
day=px.rename(columns={'000985.CSI':'中证全指','000300.SH':'沪深300','000905.SH':'中证500','000852.SH':'中证1000'}).pct_change(fill_method=None)
for key,weights in [('三宽基等权',[1/3,1/3,1/3]),('三宽基5:3:2',[.5,.3,.2]),('500/1000各半',[0,.5,.5])]:
    day[key]=day[['沪深300','中证500','中证1000']].mul(weights,axis=1).sum(axis=1,min_count=3)
day['可比个股每日等权']=pop['每日个股等权收益']
market_ret=np.expm1(np.log1p(day).rolling(20,min_periods=20).sum()).reindex(cal)
n=pop['端点20_可比']
positive=(pop['端点20_上涨']*2>n).reindex(cal,fill_value=False)
negative=(pop['端点20_下跌']*2>n).reindex(cal,fill_value=False)
eligible=n.reindex(cal).gt(0)
mixed={}
for ref in day.columns:
    mixed[ref]=(positive & market_ret[ref].lt(-1e-12)) | (negative & market_ret[ref].gt(1e-12))
    expected=prior['个股多数 × '+ref].isin(['多数跌·指数涨','多数涨·指数跌'])
    assert mixed[ref].loc[prior.index].equals(expected)
primary='中证全指'
inc_lbl,cha_lbl,old_lbl,rev_lbl='固定现役','固定挑战者','分化用挑战者','分化用现役'
t=pd.DataFrame({inc_lbl:inc,cha_lbl:cha})
m=mixed[primary]
t[old_lbl]=inc.where(~(m & cha.notna()),cha)
def reverse(ref):
    # Ties are part of "other"; on missing data retain the incumbent as in the original experiment.
    use=eligible & market_ret[ref].notna() & ~mixed[ref] & cha.notna()
    return inc.where(~use,cha)
t[rev_lbl]=reverse(primary)
fallback='挑战者缺信号用现役'
t[fallback]=cha.combine_first(inc)
flat='反切但缺挑战信号空仓'
t[flat]=t[rev_lbl].where(cha.notna(),0.)
for ref in day.columns:
    if ref!=primary: t['反切/'+ref]=reverse(ref)
valid=inc.notna() & cha.notna() & eligible & market_ret[primary].notna()
assert (t.loc[valid,rev_lbl]+t.loc[valid,old_lbl]).equals((inc+cha).loc[valid])
pd.testing.assert_series_equal(t.loc[prior.index,old_lbl],prior['切换收盘决策'],check_names=False)
quotes=pd.read_csv(runs/'20261208-industry-cycle-r2/inputs/contracts.csv.gz',parse_dates=['date'])
market=futures_market(quotes,cal)
book=batch_close_ledgers(market,t.reindex(market['index']).fillna(0),cost_bps=3.)
net=pd.DataFrame({k:b.ret for k,b in book.items()})
cost=pd.DataFrame({k:b.cost_return for k,b in book.items()})
for k,col in [(inc_lbl,'现役扣费收益'),(cha_lbl,'挑战者扣费收益'),(old_lbl,'切换扣费收益')]:
    np.testing.assert_allclose(net.loc[prior.index,k],prior[col],rtol=0,atol=1e-12)
windows={'2016年以来':('2016-01-04','2026-12-08'),'2016–2020':('2016-01-04','2020-12-31'),'2021–2023':('2021-01-01','2023-12-31'),'2024年以来':('2024-01-02','2026-12-08')}
metrics=[]; cis=[]; counts=[]
for w,(a,b) in windows.items():
    segment=net.loc[a:b]
    for k,x in segment.items():
        metrics.append([w,k,len(x),ann_return(x),sharpe(x),max_drawdown(x),(1+x).prod(),ann_return(cost.loc[x.index,k])])
    if w in ['2016年以来','2024年以来']:
        for k in [inc_lbl,cha_lbl,fallback,old_lbl]:
            res=paired_block_bootstrap_sharpe_diff(segment[rev_lbl],segment[k],block=20,n=4000,seed=1211)
            cis.append([w,k,res['diff_sharpe'],res['ci_lo'],res['ci_hi']])
    ds=segment.index
    available=valid.reindex(ds)
    d=m.reindex(ds) & available
    counts.append([w,len(ds),d.sum(),(available&~d).sum(),(~available).sum(),(d & inc.reindex(ds).ne(cha.reindex(ds))).sum()])
summary=pd.DataFrame(metrics,columns=['窗口','期货策略','交易日','算术年化净收益','夏普','最大回撤','期末净值','算术年化交易成本'])
intervals=pd.DataFrame(cis,columns=['窗口','与反向切换对照的策略','反切减对照夏普差','95%下限','95%上限'])
route=pd.DataFrame(counts,columns=['窗口','决策日','分化选现役','其余选挑战者','缺信号或状态用现役','分化且两方向不同'])
assert (route.iloc[:,2:5].sum(axis=1)==route['决策日']).all()
key4=[inc_lbl,cha_lbl,old_lbl,rev_lbl]
annual=pd.DataFrame([(year,*((1+x).prod()-1).tolist()) for year,x in net.loc[prior.index,key4].groupby(prior.index.year)],columns=['年',*key4])
net_disp=(net[rev_lbl]-net[fallback]).loc['2024':]
print('daily diagnostic',net_disp.nlargest(3).round(5).to_dict(),round(net_disp.sum(),6))
export=pd.concat({'目标仓位':t.loc[prior.index,key4],'净日收益':net.loc[prior.index],'成本':cost.loc[prior.index,key4]},axis=1)
export.to_parquet(out/'daily.parquet')
summary.to_csv(out/'metrics.csv',index=False,encoding='utf-8-sig')
with pd.ExcelWriter(out/'期货反向切换.xlsx',engine='openpyxl') as writer:
    spec=pd.DataFrame([('主检验','过去20日，A股上涨或下跌家数严格过半，且方向与中证全指相反即分化；两种分化均选现役，其余（含无绝对多数或指数持平）选挑战者。'),
        ('不可用','行业信号或市场状态缺失时延用现役。固定挑战者在缺信号时空仓；另列使用相同回退规则的挑战者及缺信号空仓的反向切换作为对照。'),
        ('执行','T收盘决策，T+1收盘成交，T+2收盘开始体现持仓收益；同一历史IC/IM合约，单边3基点并计换月与调仓。'),
        ('选择','反向规则在查看前一轮同段结果后提出。2016以来和2024年以来均为回顾性样本。置信区间为4000次20交易日配对移动块抽样，未调整事后选择。')],columns=['项目','说明'])
    for title,frame in [('说明',spec),('主要结果',summary[summary['期货策略'].isin(key4)]),('缺信号与其他指数',summary),('配对区间',intervals),('规则使用日数',route),('逐年净收益',annual)]:
        frame.to_excel(writer,sheet_name=title,index=False)
        ws=writer.sheets[title]; ws.freeze_panes='B2';ws.auto_filter.ref=ws.dimensions
        from openpyxl.utils import get_column_letter
        for j,c in enumerate(frame,1):
            ws.column_dimensions[get_column_letter(j)].width=115 if c=='说明' else 29 if c=='期货策略' else 20
            if pd.api.types.is_float_dtype(frame[c]):
                form='0.00%' if c in ['算术年化净收益','最大回撤','算术年化交易成本'] or title=='逐年净收益' else '0.00'
                for row in ws.iter_rows(min_row=2,min_col=j,max_col=j):row[0].number_format=form
print(summary[~summary['期货策略'].str.startswith('反切/')].round(4).to_string(index=False))
print('CI',intervals.round(3).to_string(index=False));print(route.to_string(index=False)); print(annual.tail(3).round(3).to_string(index=False))
print('Other indices',summary[summary['期货策略'].str.startswith('反切/')].pivot(index='期货策略',columns='窗口',values='夏普').round(3).to_string())
# Chart uses exactly the four net ledgers with the first close-to-close return retained.
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator
from matplotlib.dates import YearLocator, MonthLocator, DateFormatter
plt.rcParams.update({'font.family':font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),'axes.unicode_minus':False,'font.size':11,'axes.spines.top':False,'axes.spines.right':False})
fig,axs=plt.subplots(1,2,figsize=(13.6,5.9))
fig.subplots_adjust(left=.071,right=.974,bottom=.205,top=.745,wspace=.19)
fig.text(.07,.916,'期货净值：分化时用现役，其余用挑战者',fontsize=22,weight='bold',color='#1a3540')
fig.text(.071,.84,'个股多数涨跌方向 × 中证全指方向　｜　20 个交易日回看　｜　截至 2026-12-08',fontsize=12,color='#506369')
colors={inc_lbl:'#293f56',cha_lbl:'#bc5e31',old_lbl:'#928393',rev_lbl:'#007a68'}
for ax,w in zip(axs,['2016年以来','2024年以来']):
    a,b=windows[w]
    seg=net.loc[a:b,key4]; nav=(1+seg).cumprod()
    nav=pd.concat([pd.DataFrame(1.,index=[seg.index[0]-pd.Timedelta(days=1)],columns=key4),nav])
    for k in key4:
        ax.plot(nav.index,nav[k],color=colors[k],ls='--' if k==old_lbl else '-',lw=1.9 if k==rev_lbl else 1.35,label=f'{k}  {nav[k].iat[-1]:.2f}')
    if w.startswith('2016'):
        ax.set_yscale('log')
        ax.yaxis.set_major_locator(FixedLocator([1,2,4,8,16,32]));ax.yaxis.set_minor_locator(NullLocator());ax.yaxis.set_major_formatter(FuncFormatter(lambda v,pos:f'{v:g}'))
        ax.xaxis.set_major_locator(YearLocator(2));ax.xaxis.set_major_formatter(DateFormatter('%Y'))
    else:
        ax.xaxis.set_major_locator(MonthLocator(bymonth=[1,7]));ax.xaxis.set_major_formatter(DateFormatter('%Y-%m'))
    ax.tick_params(axis='x',labelsize=9)
    ax.set_title(w+('（对数刻度）' if w.startswith('2016') else ''),loc='left',pad=10,fontsize=14)
    ax.set_ylabel('净值（期初为 1）');ax.grid(axis='y',alpha=.2)
    ax.legend(loc='upper left',fontsize=9,frameon=False)
fig.text(.07,.079,'每段单独从净值 1 起算。原切换为分化时用挑战者、其余用现役；缺信号回退与配对区间见工作簿。',color='#506369',fontsize=10.5)
fig.savefig(out/'期货反向切换净值.png',dpi=150);plt.close(fig)
