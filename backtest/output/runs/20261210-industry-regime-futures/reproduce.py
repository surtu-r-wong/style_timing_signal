"""Compare the incumbent and CITIC leader/low-volatility futures rules across market regimes."""
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ann_return, max_drawdown, sharpe
from backtest.paired_bootstrap import moving_block_indices, paired_block_bootstrap_sharpe_diff

OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
BASE = RUNS / '20261208-industry-cycle-r2' / 'inputs'
INPUT = RUNS / '20261209-industry-hierarchy-returns'
HIER = RUNS / '20261209-industry-hierarchy-backtest'
START, STOP = '2016-01-04', '2026-12-08'
WINDOWS = {'2016年以来': (START, STOP), '2016–2020': (START, '2020-12-31'),
           '2021–2023': ('2021-01-01', '2023-12-31'), '2024年以来': ('2024-01-01', STOP)}
STATES = ['普涨','普跌','分化','温和混合']
PRIMARY = (20,70)
SPECS = [PRIMARY,(1,70),(5,70),(20,80)]
INC, CHA, SWITCH = '现役','挑战者','分化用挑战者'
ledger = pd.read_parquet(HIER/'daily/futures-CITIC_L1.parquet')
calendar = ledger.index
assert calendar.is_monotonic_increasing and calendar.is_unique
inc = ledger['side']['incumbent']
cha = ledger['side']['252_8_stable']
panels = [pd.read_parquet(INPUT/f'CITIC_L1-{version}.parquet') for version in (2013,2020)]
assert all(p.index.equals(calendar[(calendar>=p.index[0]) & (calendar<=p.index[-1])]) for p in panels)
assert panels[0].index[-1] < panels[1].index[0]

def make_features(horizon):
    blocks=[]
    for panel in panels:
        returns=np.expm1(np.log1p(panel).rolling(horizon,min_periods=horizon).sum())
        complete=returns.notna().all(axis=1)
        # Share of positive / negative sectors is zero-safe and never treats missing as flat.
        up=returns.gt(0).sum(axis=1).div(panel.shape[1]).where(complete)
        down=returns.lt(0).sum(axis=1).div(panel.shape[1]).where(complete)
        gap=(returns.quantile(.75,axis=1)-returns.quantile(.25,axis=1)).where(complete)
        history=gap.shift().rolling(252,min_periods=252).median()
        blocks.append(pd.DataFrame({'上涨占比':up,'下跌占比':down,'四分位距':gap,'此前252日中位数':history}))
    return pd.concat(blocks).reindex(calendar)

def classify(f,pct):
    valid=f.notna().all(axis=1)
    state=pd.Series(pd.NA,index=f.index,dtype='string')
    state.loc[valid]='温和混合'
    state.loc[valid & (f['四分位距']>f['此前252日中位数'])]='分化'
    state.loc[valid & (f['上涨占比']>=pct/100)]='普涨'
    state.loc[valid & (f['下跌占比']>=pct/100)]='普跌'
    return state

features={h:make_features(h) for h in {s[0] for s in SPECS}}
states={spec:classify(features[spec[0]],spec[1]) for spec in SPECS}
f=features[20]
quotes=pd.read_csv(BASE/'contracts.csv.gz',parse_dates=['date'])
market=futures_market(quotes,calendar)
objective_signals=pd.DataFrame({INC:inc,CHA:cha})
def policy_name(spec):
    return SWITCH if spec==PRIMARY else f'{SWITCH}_{spec[0]}日_{spec[1]}%'
def active(spec):
    return states[spec].eq('分化').fillna(False) & cha.notna() & inc.notna()
for spec in SPECS:
    objective_signals[policy_name(spec)]=inc.where(~active(spec),cha)
books=batch_close_ledgers(market,objective_signals.reindex(market['index']).fillna(0))
net=pd.DataFrame({k:v.ret for k,v in books.items()})
cost=pd.DataFrame({k:v.cost_return for k,v in books.items()})
for k,col in [(INC,'incumbent'),(CHA,'252_8_stable')]:
    np.testing.assert_allclose(net[k],ledger['net'][col].loc[net.index],rtol=0,atol=1e-12)

# For a cross-strategy conditional comparison require both dated signals which earned the P&L.
available=inc.notna() & cha.notna()
eligible=available.shift(2,fill_value=False)
diverged=(inc.ne(cha)&available).shift(2,fill_value=False)
net=net.reindex(calendar)
cost=cost.reindex(calendar)
diff=(net[CHA]-net[INC])*10000
summary=[]
interactions=[]
robust=[]
strata=[]
for spec,observed in states.items():
    for lag in (0,2):
        state=observed.shift(lag)
        for window,(a,b) in WINDOWS.items():
            part=net.loc[a:b]
            dates=part.index
            valid=eligible.loc[dates] & state.loc[dates].notna()
            flags=state.loc[dates].where(valid)
            masks=[flags.eq(k).fillna(False).to_numpy(dtype=bool) for k in STATES]
            vals=diff.loc[dates].to_numpy()
            for k,mask in zip(STATES,masks):
                di=dates[mask]
                pairs=part.loc[di,[INC,CHA]]
                ds=di[diverged.loc[di].to_numpy()]
                summary.append([spec[0],spec[1],lag,window,k,len(di),len(ds),
                                pairs[INC].mean()*10000,pairs[CHA].mean()*10000,diff.loc[di].mean(),
                                diff.loc[ds].mean(),diff.loc[di].sum()])
            broad=masks[0]|masks[1]
            high=masks[2]
            contrast=vals[high].mean()-vals[broad].mean()
            robust.append([spec[0],spec[1],lag,window,valid.sum(),high.sum(),vals[high].mean(),broad.sum(),vals[broad].mean(),contrast])
            if spec!=PRIMARY: continue
            # Sample aligned, contiguous blocks of calendar days; do not glue same-regime days together.
            ci=[]
            labels=np.column_stack([*masks,broad])
            weighted=labels*vals[:,None]
            rng=np.random.default_rng(1210)
            for batch in range(20):
                ix=moving_block_indices(len(dates),20,200,rng)
                cnt=labels[ix].sum(axis=1)
                sm=weighted[ix].sum(axis=1)
                avg=np.divide(sm,cnt,where=cnt>0,out=np.full(sm.shape,np.nan))
                ci.append(np.column_stack([avg,avg[:,2]-avg[:,4]]))
            ci=np.vstack(ci)
            estimates=[*[vals[m].mean() for m in masks],vals[broad].mean(),contrast]
            for i,key in enumerate([*STATES,'普涨普跌合计','分化减普涨普跌']):
                lower,upper=np.nanquantile(ci[:,i],[.025,.975])
                interactions.append([lag,window,key,estimates[i],lower,upper,int(np.isfinite(ci[:,i]).sum())])
            # Check whether overriding breadth obscures high dispersion among broadly moving markets.
            dispersive=(f['四分位距']>f['此前252日中位数']).shift(lag).reindex(dates).eq(True)
            for key,mask in [('普涨',masks[0]),('普跌',masks[1]),('方向混合',masks[2]|masks[3])]:
                for high_spread in [True,False]:
                    ds=dates[mask & (dispersive==high_spread).to_numpy()]
                    strata.append([lag,window,key,high_spread,len(ds),diff.loc[ds].mean()])
summary=pd.DataFrame(summary,columns=['回看日','广度门槛%','收益相对状态滞后日','窗口','状态','交易日','仓位分歧日','现役日均bp','挑战者日均bp','挑战者减现役日均bp','仅仓位分歧日日均差bp','算术累计差bp'])
robust=pd.DataFrame(robust,columns=['回看日','广度门槛%','收益相对状态滞后日','窗口','共同有效日','分化日','分化日均差bp','普涨普跌日','普涨普跌日均差bp','分化减普涨普跌bp'])
intervals=pd.DataFrame(interactions,columns=['收益相对状态滞后日','窗口','比较','日均差或差中差bp','95%下限','95%上限','有效抽样'])
strata=pd.DataFrame(strata,columns=['收益相对状态滞后日','窗口','广度','高分散','交易日','日均差bp'])
results=[]
for window,(a,b) in WINDOWS.items():
    for k,r in net.loc[a:b].items():
        results.append([window,k,len(r),ann_return(r),sharpe(r),max_drawdown(r),(1+r).prod(),cost.loc[a:b,k].mean()*245])
perf=pd.DataFrame(results,columns=['窗口','策略','交易日','年化净收益','夏普','最大回撤','期末净值','年化交易成本'])
switch_ci=[]
for w in ['2016年以来','2024年以来']:
    a,b=WINDOWS[w]
    rst=paired_block_bootstrap_sharpe_diff(net.loc[a:b,SWITCH],net.loc[a:b,INC],block=20,n=4000,seed=1210)
    switch_ci.append([w,rst['diff_sharpe'],rst['ci_lo'],rst['ci_hi']])
switch_ci=pd.DataFrame(switch_ci,columns=['窗口','切换减现役夏普','95%下限','95%上限'])
assert not summary[['交易日','现役日均bp','挑战者日均bp']].isna().any().any()
for spec in SPECS:
    assert not (active(spec) & cha.isna()).any()
for window,(a,b) in WINDOWS.items():
    data=summary[(summary['窗口']==window)&(summary['回看日']==20)&(summary['广度门槛%']==70)&(summary['收益相对状态滞后日']==2)]
    d=diff.loc[a:b]
    valid=(eligible & states[PRIMARY].shift(2).notna()).reindex(d.index)
    assert data['交易日'].sum()==valid.sum()
    np.testing.assert_allclose(data['算术累计差bp'].sum(),d[valid].sum(),atol=1e-9)
full_daily=f.copy()
full_daily['当期状态']=states[PRIMARY]
full_daily['当日盈亏对应状态']=states[PRIMARY].shift(2)
full_daily['比较双方当期决策均可用']=available
full_daily['当日盈亏对应两信号均可用']=eligible
full_daily['当日选择挑战者']=active(PRIMARY)
for k in [INC,CHA,SWITCH]:
    full_daily[k+'收盘目标']=objective_signals[k]
    full_daily[k+'净日收益']=net[k]
full_daily=full_daily.loc[START:STOP]
full_daily.to_parquet(OUT/'daily.parquet')
main=summary[(summary['回看日']==20)&(summary['广度门槛%']==70)]
params=pd.DataFrame([
    ('对象','现役为成长价值等权多空，挑战者为中信一级过去252日领涨8对低波8。标的及合约账本完全相同。'),
    ('方向','按同一中信版本内各行业过去h个交易日复合涨跌计数。上涨或下跌占比达到门槛分别记为普涨、普跌。'),
    ('分化','其余日期中，行业区间收益四分位距高于截至前一日的过去252日中位数记为分化；其余为温和混合。先判普涨普跌。'),
    ('时间','滞后0为事后同日归因。滞后2为T收盘判定、T+1收盘执行、T+2收盘计首笔持仓收益。净日收益含当日实际交易费用。'),
    ('样本','归因只取两原策略都能在该收益日持有有效决策仓位、状态可算的同日。策略回测保留完整日历。缺少状态或挑战者信号时切换策略执行现役。'),
    ('切换','只在分化状态切换到挑战者，其他状态用现役。用选择后的目标仓位重算合约盈亏、换月、单边3bp交易费。'),
    ('统计','1bp = 0.01%。区间为同一交易日历连续20日移动块配对抽样4000次，未调整多重比较。近期样本已参与挑选行业挑战者。'),
    ('覆盖','中信旧版26个可用一级行业、新版30个，跨版重新预热；现行实验以2016-01-04至2026-12-08为全窗口。'),
],columns=['项目','说明'])
# Decompose only days when the two decision-date signals choose different exposure.
direction = []
held_inc=inc.shift(2)
held_cha=cha.shift(2)
main_state=states[PRIMARY].shift(2)
for window,(a,b) in WINDOWS.items():
    sample=net.loc[a:b]
    for label in STATES:
        for sign in [-1.,1.]:
            mask=(main_state.eq(label).fillna(False) & eligible & diverged & held_cha.eq(sign) & held_inc.eq(-sign))
            ds=sample.index[mask.reindex(sample.index).to_numpy(dtype=bool)]
            delta=diff.loc[ds].sort_values()
            direction.append([window,label,int(sign),int(-sign),len(ds),delta.mean(),
                              sample.loc[ds,CHA].mean()*10000,sample.loc[ds,INC].mean()*10000,
                              delta.gt(0).mean(),delta.tail(3).sum(),delta.sum()])
direction=pd.DataFrame(direction,columns=['窗口','状态','挑战者持仓','现役持仓','交易日','日均差bp','挑战者日均bp','现役日均bp','挑战者日胜率','最大三日差值之和bp','算术累计差bp'])
with pd.ExcelWriter(OUT/'期货行情分化检验.xlsx',engine='openpyxl') as writer:
    for name,tab in [('定义',params),('条件收益',main),('配对区间',intervals),('切换绩效',perf),('切换夏普区间',switch_ci),('其他窗口门槛',robust),('全部条件明细',summary),('广度和分散度交叉',strata),('仓位相反时',direction)]:
        tab.to_excel(writer,sheet_name=name,index=False)
        ws=writer.sheets[name]
        ws.freeze_panes='B2'
        ws.auto_filter.ref=ws.dimensions
        from openpyxl.utils import get_column_letter
        for j,c in enumerate(tab.columns,1):
            width=108 if c=='说明' else max(14,min(30,len(c)*2+3))
            ws.column_dimensions[get_column_letter(j)].width=width
            if c in ['年化净收益','最大回撤','年化交易成本'] or pd.api.types.is_float_dtype(tab[c]):
                fmt='0.00%' if c in ['年化净收益','最大回撤','年化交易成本'] else '0.00'
                for cell in list(ws.columns)[j-1][1:]: cell.number_format=fmt
main.to_csv(OUT/'conditional_returns.csv',encoding='utf-8-sig',index=False)
print('OUTCOMES')
print(main[main['窗口'].isin(['2016年以来','2024年以来'])][['窗口','收益相对状态滞后日','状态','交易日','仓位分歧日','现役日均bp','挑战者日均bp','挑战者减现役日均bp']].round(2).to_string(index=False))
print('INTERACTIONS')
print(intervals[intervals['比较'].eq('分化减普涨普跌')].round(2).to_string(index=False))
print('STRATEGY')
print(perf[(perf['窗口'].isin(['2016年以来','2024年以来']))].round(4).to_string(index=False))
print(switch_ci.round(3).to_string(index=False))
print('SENSITIVITY')
print(robust[(robust['窗口'].isin(['2016年以来','2024年以来']))&(robust['收益相对状态滞后日']==2)].round(2).to_string(index=False))
# Export a figure for the fixed, lag-2 specification.
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.dates import MonthLocator, DateFormatter
font=font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name()
plt.rcParams.update({'font.family':font,'axes.unicode_minus':False,'font.size':11,'axes.spines.top':False,'axes.spines.right':False})
fig,(ax,nav_ax)=plt.subplots(1,2,figsize=(14,5.9),gridspec_kw={'width_ratios':[1,1.18]})
fig.subplots_adjust(left=.084,right=.973,top=.725,bottom=.25,wspace=.29)
fig.text(.08,.922,'行业分化时，切换期货信号是否增益？',fontsize=22,weight='bold',color='#203843')
fig.text(.08,.852,'过去 20 日划分行情，收盘确认后于次日收盘执行　｜　截至 2026-12-08',fontsize=12,color='#4d6269')
ax.set_title('挑战者相对现役的日均净收益差',loc='left',pad=13,fontsize=14)
for j,(w,c) in enumerate([('2016年以来','#466079'),('2024年以来','#af572e')]):
    sub=intervals[(intervals['窗口']==w)&(intervals['收益相对状态滞后日']==2)].set_index('比较').loc[STATES]
    y=np.arange(4)+(j-.5)*.21; x=sub['日均差或差中差bp'].to_numpy()
    ax.hlines(y,sub['95%下限'],sub['95%上限'],color=c,lw=1.65)
    ax.scatter(x,y,color=c,s=30,label=w.replace('年',' 年'),zorder=3)
ax.axvline(0,color='#76868b',lw=1,ls='--')
ax.set_yticks(range(4),STATES);ax.set_ylim(3.5,-.5)
ax.set_xlabel('基点／交易日（正值表示挑战者收益较高）')
ax.set_axisbelow(True); ax.grid(axis='x',alpha=.21)
ax.legend(loc='upper center',bbox_to_anchor=(.51,-.21),ncol=2,frameon=False,fontsize=10)
nav_ax.set_title('2024 年以来期货净值',loc='left',pad=13,fontsize=14)
recent_net=net.loc['2024':STOP,[INC,CHA,SWITCH]]
nav=(1+recent_net).cumprod()
nav=pd.concat([pd.DataFrame(1.,index=[pd.Timestamp('2023-12-29')],columns=nav.columns),nav])
for k,c in [(INC,'#263c52'),(CHA,'#b35a32'),(SWITCH,'#11776d')]:
    nav_ax.plot(nav.index,nav[k],label=f'{k}  {nav[k].iat[-1]:.2f}',color=c,lw=1.65)
nav_ax.set_xlim(nav.index[0],nav.index[-1]+pd.Timedelta(days=9))
nav_ax.xaxis.set_major_locator(MonthLocator(bymonth=[1,7]));nav_ax.xaxis.set_major_formatter(DateFormatter('%Y-%m'))
nav_ax.tick_params(axis='x',labelsize=9)
nav_ax.set_ylabel('净值（期初为 1）')
nav_ax.grid(axis='y',alpha=.21)
nav_ax.legend(loc='upper center',bbox_to_anchor=(.52,-.21),ncol=3,columnspacing=.8,handlelength=1.5,fontsize=9,frameon=False)
fig.text(.08,.045,'左图线段为 20 日分块配对抽样的 95% 区间。右图在分化时使用行业挑战者，其余时间使用现役，同一合约账本计入换手和换月成本。',fontsize=10,color='#4d6269')
fig.savefig(OUT/'期货分化检验.png',dpi=150)
plt.close(fig)
