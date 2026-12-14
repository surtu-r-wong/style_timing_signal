"""Fixed opposite-direction routing: change only the market-regime decision parameters."""
from itertools import product
from pathlib import Path
import json
import numpy as np
import pandas as pd
from backtest.industry_cycle import futures_market
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import ANN
from backtest.paired_bootstrap import paired_block_bootstrap_sharpe_diff

OUT=Path(__file__).resolve().parent
RUNS=OUT.parent
ORIGINAL=RUNS/'20261210-reversed-regime-futures'
BASE=RUNS/'20261208-industry-cycle-r2/inputs'
H=[1,5,10,20,40,60,120]
P=[50,52.5,55,60,65,70]
B=[0,.5,1,2]
C=[1,2,3,5]
SPECS=list(product(H,P,B,C))
DEFAULT=(20,50,0,1)
assert len(SPECS)==672
PERIODS={'训练':('2016-01-04','2020-12-31'),'验证':('2021-01-04','2023-12-29'),
         '近期':('2024-01-02','2026-12-08'),'全期':('2016-01-04','2026-12-08')}
PARAMS=['回看日','个股门槛%','指数门槛%','确认日']
def name(spec):
    h,p,b,c=spec
    return f'{h}日/{p:g}%/{b:g}%/{c}日'
def make_routes(calendar,pop,close,inc,cha):
    """Each available close votes for exactly one source; confirmation is symmetric on entry/exit."""
    hs,ps,bs,cs=np.array(SPECS).T
    all_raw=np.zeros((len(calendar),len(SPECS)),dtype=bool)
    usable=np.zeros_like(all_raw)
    for h in H:
        # Exactly the prior freeze's ratio and trailing-compound definitions, without forward fill.
        ret=np.expm1(np.log1p(close.pct_change(fill_method=None)).rolling(h).sum()).reindex(calendar).to_numpy()
        n=pop[f'端点{h}_可比'].reindex(calendar).to_numpy()
        up=pop[f'端点{h}_上涨'].reindex(calendar).to_numpy()
        down=pop[f'端点{h}_下跌'].reindex(calendar).to_numpy()
        pos=hs==h
        major_up=(up[:,None]*100>n[:,None]*ps[pos])
        major_dn=(down[:,None]*100>n[:,None]*ps[pos])
        bound=np.maximum(1e-12,bs[pos]/100)
        all_raw[:,pos]=(major_up & (ret[:,None]<-bound)) | (major_dn & (ret[:,None]>bound))
        valid=np.isfinite(ret)&(n>0)&cha.notna().to_numpy()&inc.notna().to_numpy()
        usable[:,pos]=valid[:,None]
    current=np.ones(len(SPECS),dtype=bool)
    pending=np.zeros(len(SPECS),dtype='int16')
    route=np.zeros_like(all_raw)
    for i,(raw,ok) in enumerate(zip(all_raw,usable)):
        pending=np.where(ok & (raw!=current),pending+1,0)
        current=np.where(~ok,True,np.where(pending>=cs,raw,current))
        pending=np.where(raw==current,0,pending)
        route[i]=current
    one=cs==1
    np.testing.assert_array_equal(route[:,one],all_raw[:,one]|~usable[:,one])
    assert not ((~route) & ~usable).any()
    return route,usable

def stats(index,x,cost,position,route,usable,window):
    a,b=PERIODS[window]
    sl=index.slice_indexer(a,b)
    y=x[sl]; fees=cost[sl]; pos=position[sl]; rt=route[sl]; av=usable[sl]
    nav=(1+y).cumprod(axis=0)
    peak=np.maximum(1,np.maximum.accumulate(nav,axis=0))
    return pd.DataFrame({'窗口':window,'交易日':len(y),'夏普':y.mean(axis=0)*np.sqrt(ANN)/y.std(axis=0,ddof=1),
        '算术年化净收益':y.mean(axis=0)*ANN,'最大回撤':(nav/peak-1).min(axis=0),'期末净值':nav[-1],
        '换信号次数':(rt[1:]!=rt[:-1]).sum(axis=0),'多空翻转次数':(pos[1:]*pos[:-1]==-1).sum(axis=0),
        '年化交易成本':fees.mean(axis=0)*ANN,'有效期内选现役天数':(rt & av).sum(axis=0),
        '回退现役天数':(~av).sum(axis=0)})

def summarize():
    pop=pd.read_parquet(OUT/'stock_breadth.parquet')
    close=pd.read_parquet(OUT/'index_closes.parquet')['000985.CSI']
    original=pd.read_parquet(RUNS/'20261209-industry-hierarchy-backtest/daily/futures-CITIC_L1.parquet')
    inc=original['side']['incumbent']; cha=original['side']['252_8_stable']; cal=original.index
    previous=pd.read_parquet(ORIGINAL/'daily.parquet')
    market=futures_market(pd.read_csv(BASE/'contracts.csv.gz',parse_dates=['date']),cal)
    idx=market['index']
    route,available=make_routes(cal,pop,close,inc,cha)
    ids=cal.get_indexer(idx)
    route,available=route[ids],available[ids]
    pos=np.where(route,inc.reindex(idx).fillna(0).to_numpy()[:,None],cha.reindex(idx).fillna(0).to_numpy()[:,None])
    orig_i=SPECS.index(DEFAULT)
    check=idx.get_indexer(previous.index)
    assert np.all(check>=0)
    np.testing.assert_array_equal(pos[check,orig_i],previous['目标仓位']['分化用现役'])
    net=np.empty(pos.shape)
    cost=np.empty(pos.shape)
    for j in range(0,len(SPECS),32):
        end=min(j+32,len(SPECS))
        books=batch_close_ledgers(market,pd.DataFrame(pos[:,j:end],index=idx,columns=range(j,end)),cost_bps=3.)
        for c,book in books.items():
            net[:,c]=book.ret
            cost[:,c]=book.cost_return
    np.testing.assert_allclose(net[check,orig_i],previous['净日收益']['分化用现役'],atol=1e-12,rtol=0)
    np.testing.assert_allclose(cost[check,orig_i],previous['成本']['分化用现役'],atol=1e-12,rtol=0)
    summary=[]
    for window in PERIODS:
        s=stats(idx,net,cost,pos,route,available,window)
        summary.append(pd.concat([pd.DataFrame(SPECS,columns=PARAMS),s],axis=1))
    grid=pd.concat(summary,ignore_index=True)
    base_metrics=pd.read_csv(ORIGINAL/'metrics.csv')
    winmap={'2016–2020':'训练','2021–2023':'验证','2024年以来':'近期','2016年以来':'全期'}
    base_metrics=base_metrics[base_metrics['期货策略'].isin(['固定现役','固定挑战者','分化用现役','挑战者缺信号用现役'])].copy()
    base_metrics['窗口']=base_metrics['窗口'].map(winmap)
    for window in PERIODS:
        cell=grid[grid['窗口']==window].iloc[orig_i]
        ref=base_metrics[(base_metrics['窗口']==window)&(base_metrics['期货策略']=='分化用现役')].iloc[0]
        for field in ['夏普','算术年化净收益','最大回撤','期末净值','算术年化交易成本']:
            ours='年化交易成本' if field=='算术年化交易成本' else field
            np.testing.assert_allclose(cell[ours],ref[field],atol=1e-10,rtol=0)
    # Select using only the two pre-2024 Sharpe comparisons. Later data is excluded even from tie-breaking.
    pivot=grid.pivot(index=PARAMS,columns='窗口',values='夏普')
    flips=grid.pivot(index=PARAMS,columns='窗口',values='换信号次数')
    fixed=base_metrics[base_metrics['期货策略'].isin(['固定现役','固定挑战者'])].groupby('窗口')['夏普'].max()
    early=pivot[['训练','验证']].sub(fixed[['训练','验证']],axis=1)
    choose=pd.DataFrame({'较弱窗口的相对夏普':early.min(axis=1),'早期换信号数':flips['训练']+flips['验证']}).reset_index()
    choose=choose.sort_values(['较弱窗口的相对夏普','早期换信号数',*PARAMS],ascending=[False,True,True,True,True,True],kind='stable')
    early_spec=tuple(choose.iloc[0][PARAMS])
    late_spec=tuple(pivot['近期'].idxmax())
    full_spec=tuple(pivot['全期'].idxmax())
    selected={'原参数':DEFAULT,'纯早期选取':early_spec,'近期事后第一':late_spec,'长样本事后第一':full_spec}
    selected_rows=[]
    for label,k in selected.items():
        frame=grid.set_index(PARAMS).loc[[k]].reset_index()
        frame.insert(0,'选择方式',label); selected_rows.append(frame)
    selected_table=pd.concat(selected_rows)
    refdays=previous.index
    intervals=[]
    for label,k in [('纯早期选取',early_spec),('原参数',DEFAULT)]:
        y=pd.Series(net[:,SPECS.index(k)],index=idx)
        for w in ['近期','全期']:
            a,b=PERIODS[w]
            for ref in ['固定现役','固定挑战者','分化用现役']:
                if k==DEFAULT and ref=='分化用现役': continue
                x=previous['净日收益'][ref].loc[a:b]
                z=paired_block_bootstrap_sharpe_diff(y.reindex(x.index),x,block=20,n=4000,seed=1210)
                intervals.append([label,w,ref,z['diff_sharpe'],z['ci_lo'],z['ci_hi']])
    ci=pd.DataFrame(intervals,columns=['选择方式','窗口','参照','夏普差','95%下限','95%上限'])
    distinct=[]
    for w in PERIODS:
        a,b=PERIODS[w]; sl=idx.slice_indexer(a,b)
        sub=grid[grid['窗口']==w]
        stronger=fixed[w]
        baseline=sub.iloc[orig_i]
        distinct.append([w,len(sub),len({v.tobytes() for v in pos[sl].T}),int((sub['夏普']>stronger+1e-10).sum()),
            int((sub['夏普']>baseline['夏普']+1e-10).sum()),
            int(((sub['夏普']>=baseline['夏普']-1e-10)&(sub['换信号次数']<baseline['换信号次数'])).sum()),
            int(((sub['夏普']>=baseline['夏普']-1e-10)&(sub['多空翻转次数']<baseline['多空翻转次数'])).sum()),
            sub['夏普'].min(),sub['夏普'].median(),sub['夏普'].max()])
    counts=pd.DataFrame(distinct,columns=['窗口','参数组','不同目标仓位路径','夏普超两条固定策略','夏普超原参数','换信号更少且夏普至少持平','翻仓更少且夏普至少持平','最低夏普','中位夏普','最高夏普'])
    marg=[]
    for c in PARAMS:
        tmp=grid.groupby(['窗口',c]).agg(中位夏普=('夏普','median'),中位换信号次数=('换信号次数','median'),中位翻仓次数=('多空翻转次数','median')).reset_index().rename(columns={c:'数值'})
        tmp.insert(1,'参数',c);marg.append(tmp)
    margins=pd.concat(marg,ignore_index=True)
    one=[]
    pars=np.array(SPECS)
    for j,k in enumerate(PARAMS):
        for row in grid[((grid[[p for p in PARAMS if p!=k]]==[DEFAULT[i] for i in range(4) if i!=j]).all(axis=1))].to_dict('records'):
            row={'变化参数':k,**row}
            one.append(row)
    single=pd.DataFrame(one)
    full_daily=previous['净日收益'][['固定现役','固定挑战者']].copy()
    for label,k in selected.items():
        full_daily[label]=net[check,SPECS.index(k)]
    full_daily.to_parquet(OUT/'selected_daily.parquet')
    grid.to_csv(OUT/'parameter_grid.csv',index=False,encoding='utf-8-sig')
    note=pd.DataFrame([
        ('固定条件','个股多数方向与中证全指同窗涨跌反向为分化，分化用现役，其余用中信一级一年领涨8/低波8。缺少行情或挑战者信号时立即用现役。'),
        ('门槛','上涨或下跌股数须严格超过分母乘设定比例。指数同窗累计涨跌幅绝对值须严格大于门槛。门槛以内走其余状态；平盘股在分母。'),
        ('确认','进入和退出分化均需连续指定交易日要求换源才换；未满足则继续原信号来源。缺信号强制回退后重新累计。确认期间所用信号本身仍可每天变向。'),
        ('执行','T收盘给目标，T+1收盘成交。IC/IM真实合约，单边3基点，计入换月和调仓，2016-01-04至2026-12-08。'),
        ('频率','换信号为相邻决策日所用来源变化，含回退。翻仓为目标方向直接从多到空或从空到多。窗口第一天不计与上个窗口相接的切换。'),
        ('比较','事前选法取2016–2020与2021–2023两窗中较差的相对夏普最大者；比较对象为每窗两条固定策略中较强者。同分按早期少切换、参数顺序。近期或全期榜首均为事后排名。'),
        ('限制','挑战者的行业参数和反向切换方向本身已参考2024年以来历史，后段重放不是独立前瞻；672组共享行情，部分仓位路径相同。'),
    ],columns=['项目','说明'])
    from openpyxl.utils import get_column_letter
    with pd.ExcelWriter(OUT/'四象限参数扫描.xlsx',engine='openpyxl') as writer:
        for tab,frame in [('口径',note),('代表配置',selected_table),('一次改变一个参数',single),('参数边际',margins),('网格统计',counts),('固定策略',base_metrics),('全参数结果',grid),('早期选择依据',choose),('固定比较区间',ci)]:
            frame.to_excel(writer,sheet_name=tab,index=False); ws=writer.sheets[tab];ws.freeze_panes='B2';ws.auto_filter.ref=ws.dimensions
            for j,c in enumerate(frame.columns,1):
                ws.column_dimensions[get_column_letter(j)].width=106 if c=='说明' else max(14,min(34,len(c)*2+4))
                if pd.api.types.is_float_dtype(frame[c]):
                    fmt='0.00%' if c in ['算术年化净收益','最大回撤','年化交易成本','算术年化交易成本'] else '0.00'
                    for row in ws.iter_rows(min_row=2,min_col=j,max_col=j):row[0].number_format=fmt
    print('Chosen rows\n',selected_table.loc[selected_table['窗口'].isin(['近期','全期']),['选择方式',*PARAMS,'窗口','夏普','算术年化净收益','最大回撤','换信号次数','多空翻转次数','年化交易成本']].round(4).to_string(index=False))
    print('Counts\n',counts.round(4).to_string(index=False))
    print('One dimension at original settings\n',single[single['窗口']=='近期'][['变化参数',*PARAMS,'夏普','换信号次数','多空翻转次数']].round(3).to_string(index=False))
    print('Validation\n',ci[ci['选择方式']=='纯早期选取'].round(3).to_string(index=False))
    return grid

if __name__=='__main__': summarize()
