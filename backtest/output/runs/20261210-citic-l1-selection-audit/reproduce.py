"""Replay the frozen CITIC L1 selections and fixed, one-change futures diagnostics."""
from pathlib import Path
import numpy as np
import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from backtest.industry_hierarchy_cycle import available_scores
from backtest.industry_hierarchy_inputs import OFFICE, BASELINE
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import sharpe, ann_return, max_drawdown
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff

OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
PANEL = RUNS / '20261209-industry-hierarchy-returns'
FROZEN = RUNS / '20261209-industry-hierarchy-backtest'
RULES = {
    '原方案': '252日累计收益最高8个；252日日收益标准差最低8个',
    '两组互斥': '先选原领涨8个；其余行业中选波动最低8个',
    '跳过最近一月': '累计收益只用252日窗口中最早231日；原低波组',
    '持续领涨': '252日分12个不重叠的21日段，按收益高于同期行业中位数的段数选前8；同分按全年收益排序；原低波组',
    '上涨日高贝塔': '宽基上涨日的行业对宽基回归斜率最高8个；原低波组',
    '全年低贝塔': '原领涨组；选252日对宽基回归斜率最低8个',
    '低下行波动': '原领涨组；选252日负收益平方均值开方最低8个（正收益计零）',
    '下跌日抗跌': '原领涨组；宽基下跌日行业平均收益最高8个',
}
L = 252
N = 8
dates = pd.read_csv(BASELINE/'closes.csv.gz', usecols=['date','000905.SH','000852.SH'], index_col='date', parse_dates=True)
market = dates.pct_change(fill_method=None).mean(axis=1,skipna=False)
original_book = pd.read_parquet(FROZEN/'daily/futures-CITIC_L1.parquet')
roster = pd.read_parquet(FROZEN/'rosters/CITIC_L1.parquet').query('lookback == 252 and n == 8').set_index('first_return').sort_index()
score_parts = {k: [] for k in RULES}
months, ranks, changes, effects, alternative_lists = [], [], [], [], []
catalogs = {}
states = {}
def names(codes, mapping):
    return '、'.join(mapping[c] for c in codes)

def beta(frame, reference):
    centered = reference-reference.mean()
    return frame.mul(centered,axis=0).sum()/centered.pow(2).sum()

def ranked(series, high=False):
    return series.sort_values(ascending=not high,kind='stable').index.tolist()

for edition, file, code in [('2013','citic_2013_price_coverage.csv','verified_continuing_index'),('2020','citic_revision_index_coverage.csv','index_code')]:
    catalog = pd.read_csv(OFFICE/file,dtype=str).query("level == '1'").dropna(subset=[code]).set_index(code).name.to_dict()
    ret = pd.read_parquet(PANEL/f'CITIC_L1-{edition}.parquet').sort_index(axis=1)
    assert ret.columns.is_unique and set(ret.columns)<=set(catalog) and ret.index.is_unique
    catalogs[edition]=catalog
    legs = {k:pd.DataFrame(np.nan,index=ret.index,columns=['top','stable']) for k in RULES}
    starts = np.flatnonzero(ret.index.to_period('M')[1:]!=ret.index.to_period('M')[:-1])+1
    old=None
    for a,b in zip(starts,[*starts[1:],len(ret)]):
        if a<L: continue
        window=ret.iloc[a-L:a].dropna(axis=1)
        if window.shape[1]<2*N: continue
        first,when=ret.index[a],ret.index[a-1]
        assert when==dates.index[dates.index.get_loc(first)-1] and when.to_period('M')+1==first.to_period('M')
        m=market.reindex(window.index)
        assert m.notna().all()
        logret=np.log1p(window)
        momentum=logret.sum()
        vol=window.std()
        winners=ranked(momentum,True)
        calm=ranked(vol)
        top,low=winners[:N],calm[:N]
        ref=roster.loc[first]
        assert str(ref.edition)==edition and ref.ranked_on==when and ref.eligible==len(winners)
        assert top==ref.top.split('|') and low==ref.stable.split('|')
        blocks=logret.groupby(np.arange(L)//21).sum()
        wins=blocks.gt(blocks.median(axis=1),axis=0).sum()
        consistency=wins.loc[winners].sort_values(ascending=False,kind='stable').index.tolist()
        up=m>0
        down=m<0
        assert up.sum()>1 and down.sum()>1
        up_beta=beta(window.loc[up],m[up])
        full_beta=beta(window,m)
        alternatives={
            '原方案':(top,low),
            '两组互斥':(top,[c for c in calm if c not in top][:N]),
            '跳过最近一月':(ranked(logret.iloc[:-21].sum(),True)[:N],low),
            '持续领涨':(consistency[:N],low),
            '上涨日高贝塔':(ranked(up_beta,True)[:N],low),
            '全年低贝塔':(top,ranked(full_beta)[:N]),
            '低下行波动':(top,ranked(window.clip(upper=0).pow(2).mean().pow(.5))[:N]),
            '下跌日抗跌':(top,ranked(window.loc[down].mean(),True)[:N]),
        }
        interval=ret.iloc[a:b]
        month=str(first.to_period('M'))
        for k,(l,r) in alternatives.items():
            assert len(set(l))==len(set(r))==N
            frame=legs[k]
            frame.loc[interval.index,'top']=interval[l].mean(axis=1,skipna=False)
            frame.loc[interval.index,'stable']=interval[r].mean(axis=1,skipna=False)
            alternative_lists.append([month,k,names(l,catalog),names(r,catalog),len(set(l)&set(r))])
        overlap=[c for c in top if c in low]
        contiguous=old is not None and old[0]+1==first.to_period('M')
        nt=len(set(top)-set(old[1])) if contiguous else np.nan
        nl=len(set(low)-set(old[2])) if contiguous else np.nan
        old=(first.to_period('M'),top,low)
        months.append([month,edition,when.date(),first.date(),len(calm),names(top,catalog),names(low,catalog),len(overlap),names(overlap,catalog),nt,nl])
        states[month]={catalog[c]:int(c in top)+2*int(c in low) for c in window}
        ktop={c:i for i,c in enumerate(winners,1)}
        klow={c:i for i,c in enumerate(calm,1)}
        for c in window:
            ranks.append([month,edition,c,catalog[c],np.expm1(momentum[c]),vol[c]*np.sqrt(245),ktop[c],klow[c],c in top,c in low,full_beta[c],window[c].eq(0).sum()])
        if month!='2026-12':
            perf=legs['原方案'].loc[interval.index].copy()
            perf['market']=market.loc[interval.index]
            effects.append(perf)
        changes.append(first)
    for k,frame in legs.items():
        score_parts[k].append(available_scores(frame,'stable')['futures'])
assert pd.DatetimeIndex(changes).equals(roster.index)
wide=pd.DataFrame({k:pd.concat(v) for k,v in score_parts.items()}).reindex(dates.index)
wide=np.sign(wide)
expected=original_book['side']['252_8_stable'].reindex(wide.index)
pd.testing.assert_series_equal(wide['原方案'],expected,check_names=False,check_freq=False)
assert wide.notna().eq(wide['原方案'].notna(),axis=0).all().all()
quote=pd.read_csv(BASELINE/'contracts.csv.gz',parse_dates=['date'])
future=futures_market(quote,dates.index)
sides=wide.reindex(future['index'])
sides['现役期货']=original_book['side']['incumbent'].reindex(sides.index)
sides['现役同空窗']=sides['现役期货'].where(sides['原方案'].notna())
books=batch_close_ledgers(future,sides.fillna(0))
net=pd.DataFrame({k:v.ret for k,v in books.items()})
for k,col in [('原方案','252_8_stable'),('现役期货','incumbent')]:
    np.testing.assert_allclose(net.loc['2016':,k],original_book['net'][col].reindex(net.loc['2016':].index),atol=1e-12,rtol=0)
metrics=[]
for window,(a,b) in {'2016–2020':('2016','2020'),'2021–2023':('2021','2023'),'2024年以来':('2024','2026-12-08'),'2016年以来':('2016','2026-12-08')}.items():
    for k,r in net.loc[a:b].items():
        metrics.append([window,k,len(r),sharpe(r),ann_return(r),max_drawdown(r),(1+r).prod(),int(sides[k].reindex(r.index).notna().sum())])
metrics=pd.DataFrame(metrics,columns=['窗口','策略','交易日','夏普','算术年化净收益','最大回撤','期末净值','有效信号日'])
monthly=pd.DataFrame(months,columns=['持有月','中信版本','排名日','首个收益日','可排名行业','领涨组（高到低）','低波组（低到高）','重合数','重合行业','领涨新进数','低波新进数']).set_index('持有月')
monthly=monthly.reindex(pd.period_range(monthly.index.min(),monthly.index.max(),freq='M').astype(str)).rename_axis('持有月')
monthly['名单状态']=np.where(monthly['排名日'].isna(),'换版或预热，无完整排名','已有名单')
signal_by_month=expected.groupby(expected.index.to_period('M').astype(str)).count()
monthly['有效期货信号日']=signal_by_month.reindex(monthly.index).fillna(0).astype(int)
monthly=monthly.reset_index()
detail=pd.DataFrame(ranks,columns=['持有月','中信版本','行情代码','行业','过去252日累计收益','过去252日年化波动','收益名次','低波名次','入领涨组','入低波组','宽基贝塔','零收益天数'])
rulebook=pd.DataFrame(list(RULES.items())+[('现役期货','冻结的成长价值多空信号'),('现役同空窗','原行业信号不可用时将现役目标归零；按相同合约和成本重新回测')],columns=['策略','定义'])
counts=[]
for title,a,b in [('旧版2016起','2016-01','2019-11'),('新版至2023','2021-02','2023-12'),('近期36个月','2024-01','2026-12')]:
    sub=detail[detail['持有月'].between(a,b)]
    for key,g in sub.groupby(['行情代码','行业']):
        counts.append([title,*key,g['持有月'].nunique(),g['入领涨组'].sum(),g['入低波组'].sum(),(g['入领涨组']&g['入低波组']).sum()])
count=pd.DataFrame(counts,columns=['阶段','代码','行业','参与排名月数','领涨入选月数','低波入选月数','双入选月数'])
eff=pd.concat(effects).dropna().loc['2024':]
efm=eff.groupby(eff.index.to_period('M'))
print('recent complete months',efm.ngroups,'low vol realized',sum(g.stable.std()<g.top.std() for _,g in efm),'downmarket',len(eff[eff.market<0]),eff[eff.market<0].mean().round(5).to_dict())
print('recent changes',monthly[monthly['持有月']>='2024-01'][['领涨新进数','低波新进数']].mean().to_dict())
print('recent overlap',monthly[monthly['持有月']>='2024-01']['重合数'].value_counts().to_dict())
for yr,g in detail[detail['持有月']>='2024-01'].groupby(detail['持有月'].str[:4]):
    print(yr,[(leg,g.groupby('行业')[leg].sum().nlargest(6).to_dict()) for leg in ['入领涨组','入低波组']])
print('signal gap',expected.loc['2016':][expected.loc['2016':].isna()].index[[0,-1]])
print(metrics.pivot(index='策略',columns='窗口',values='夏普').round(3).to_string())
print(metrics[metrics['窗口']=='2024年以来'].round(4).to_string(index=False))
print('old-new eligibility',monthly.groupby('中信版本')['可排名行业'].agg(['min','max','size']))
print('max zero days',detail.groupby('中信版本')['零收益天数'].max().to_dict())
print('latest',monthly.iloc[-1].to_dict())
recent_net = net.loc['2024':'2026-12-08']
intervals = []
for strategy in RULES:
    ci = paired_block_bootstrap_sharpe_diff(recent_net[strategy],recent_net['现役期货'],block=20,n=4000,seed=1210)
    intervals.append([strategy,ci['diff_sharpe'],ci['ci_lo'],ci['ci_hi'],ci['block'],ci['n_boot']])
intervals = pd.DataFrame(intervals,columns=['策略','相对现役夏普差','95%下限','95%上限','块长','抽样次数'])
print(intervals.round(3).to_string(index=False))
pd.concat({'决策':sides,'扣费收益':net},axis=1).loc['2016':'2026-12-08'].to_parquet(OUT/'futures_daily.parquet')
monthly.to_csv(OUT/'monthly_rosters.csv',index=False,encoding='utf-8-sig')
metrics.to_csv(OUT/'selection_metrics.csv',index=False,encoding='utf-8-sig')
workbook=OUT/'行业名单与选法核查.xlsx'
with pd.ExcelWriter(workbook,engine='openpyxl') as writer:
    monthly.to_excel(writer,sheet_name='逐月原名单',index=False)
    count.to_excel(writer,sheet_name='分期入选频数',index=False)
    detail.to_excel(writer,sheet_name='逐行业排名底稿',index=False)
    metrics.to_excel(writer,sheet_name='期货试验',index=False)
    rulebook.to_excel(writer,sheet_name='选法定义',index=False)
    intervals.to_excel(writer,sheet_name='近期对现役配对区间',index=False)
    pd.DataFrame(alternative_lists,columns=['持有月','策略','领涨组','防守组','重合数']).to_excel(writer,sheet_name='各选法名单',index=False)
    defens=pd.DataFrame([{'持有月':str(m),'领涨实现波动':g.top.std()*245**.5,'低波实现波动':g.stable.std()*245**.5,'宽基下跌日数':int((g.market<0).sum()),'宽基下跌日领涨均值':g.loc[g.market<0,'top'].mean(),'宽基下跌日低波均值':g.loc[g.market<0,'stable'].mean()} for m,g in efm])
    defens.to_excel(writer,sheet_name='最近完整月防守表现',index=False)
    for ws in writer.sheets.values():
        ws.freeze_panes='C2'; ws.auto_filter.ref=ws.dimensions
        for cell in ws[1]:
            cell.fill=PatternFill('solid',fgColor='214A53')
            cell.font=Font(color='FFFFFF',bold=True)
        for i, cells in enumerate(ws.iter_cols(),1):
            h=cells[0].value
            size=17
            if h in ['领涨组（高到低）','低波组（低到高）','领涨组','防守组']: size=53
            if h=='定义': size=100
            if h in ['重合行业','名单状态']: size=40
            if h in ['持有月','中信版本','重合数','代码','交易日','行业']: size=13
            ws.column_dimensions[get_column_letter(i)].width=size
            is_pct=any(word in h for word in ['净收益','波动','累计收益','回撤','日领涨均值','日低波均值'])
            for c in cells[1:]:
                if is_pct: c.number_format='0.00%'
                elif h in ['夏普','期末净值','宽基贝塔']: c.number_format='0.00'
                elif h in ['排名日','首个收益日']: c.number_format='yyyy-mm-dd'

# A four-colour grid makes the changing membership and overlaps visible.
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.colors import ListedColormap, BoundaryNorm
from matplotlib.patches import Patch
recent_months=sorted(m for m in states if m>='2024-01')
assert len(recent_months)==36
cnames=sorted(states[recent_months[0]],key=lambda s:(-sum(states[m][s]>=2 for m in recent_months),-sum(states[m][s]%2 for m in recent_months),s))
matrix=np.array([[states[m][s] for m in recent_months] for s in cnames])
assert (matrix%2).sum(axis=0).min()==8 and (matrix>=2).sum(axis=0).max()==8
plt.rcParams.update({'font.family':font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),'axes.unicode_minus':False})
colors=['#f0f1ec','#d78049','#327c92','#704b7c']
fig,ax=plt.subplots(figsize=(14.2,10.5))
fig.subplots_adjust(left=.135,right=.972,top=.872,bottom=.096)
ax.imshow(matrix,cmap=ListedColormap(colors),norm=BoundaryNorm([-.5,.5,1.5,2.5,3.5],4),aspect='auto',interpolation='none')
ax.set_xticks(np.arange(len(recent_months)),[m[-2:] for m in recent_months],fontsize=9)
ax.set_yticks(np.arange(len(cnames)),cnames,fontsize=10)
ax.set_xticks(np.arange(-.5,len(recent_months),1),minor=True)
ax.set_yticks(np.arange(-.5,len(cnames),1),minor=True)
ax.grid(which='minor',color='white',lw=.7)
ax.tick_params(which='both',length=0)
for x in [11.5,23.5]: ax.axvline(x,color='#2a4249',lw=1.6)
for i,year in enumerate([2024,2025,2026]): ax.text((i+.5)/3,-.057,str(year),ha='center',transform=ax.transAxes,fontsize=12)
for sp in ax.spines.values(): sp.set_visible(False)
fig.text(.135,.946,'中信一级：领涨与低波每月选中了谁',fontsize=23,weight='bold',color='#16323c')
fig.text(.135,.905,'持有月 2024-01 至 2026-12　｜　每月末用过去 252 个交易日各选 8 个，下一月生效。',fontsize=12)
ax.legend([Patch(facecolor=c) for c in colors],['均未选','仅领涨','仅低波','两组重合'],loc='lower right',bbox_to_anchor=(1,1.011),ncol=4,frameon=False,fontsize=10,columnspacing=.9)
fig.savefig(OUT/'monthly_membership.png',dpi=145)
plt.close(fig)
# Check exported file completeness and the rank and membership counts for every month.
with pd.ExcelFile(workbook,engine='openpyxl') as xls:
    exported=pd.read_excel(xls,'逐月原名单')
    assert len(exported)==len(monthly) and exported['排名日'].notna().sum()==len(roster)
assert (detail.groupby('持有月')[['入领涨组','入低波组']].sum()==8).all().all()
print('exported',len(monthly),len(roster),len(detail),len(alternative_lists),len(metrics))
