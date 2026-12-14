from pathlib import Path
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator
from matplotlib.dates import MonthLocator,YearLocator,DateFormatter
from matplotlib.patches import Patch
from backtest.metrics import sharpe

out=Path(__file__).resolve().parent
data=pd.read_parquet(out/'主指数逐日.parquet')
net=data['净日收益']
rule='20%反转 牛用现役·熊用挑战者'
series=[rule,'固定现役','固定挑战者','原四象限反切']
labels=['牛现役／熊挑战者','固定现役','固定挑战者','原四象限反切']
colors=['#087967','#253d53','#bb632c','#807488']
reg=data['牛熊状态']['20%反转']
plt.rcParams.update({'font.family':font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),'axes.unicode_minus':False,'font.size':11,'axes.spines.top':False,'axes.spines.right':False})
fig,axes=plt.subplots(1,2,figsize=(14,6.2))
fig.subplots_adjust(left=.075,right=.975,bottom=.187,top=.748,wspace=.20)
fig.text(.073,.925,'20% 反转法：牛市用现役，熊市用行业挑战者',fontsize=22,weight='bold',color='#17343c')
fig.text(.073,.847,'中证全指收盘确认　｜　底色表示已确认的熊市　｜　期货账户扣费净值截至 2026-12-08',fontsize=12,color='#506269')
for ax,begin in zip(axes,['2016','2024']):
    sample=net[series].loc[begin:]; idx=sample.index
    flag=reg.loc[idx].eq(0)
    for _,g in flag.groupby(flag.ne(flag.shift()).cumsum()):
        if g.iat[0]:
            j=idx.get_loc(g.index[-1])+1
            ax.axvspan(g.index[0],idx[j] if j<len(idx) else idx[-1],color='#eee4d8',alpha=.70,lw=0)
    nav=(1+sample).cumprod()
    anchor=idx[0]-pd.Timedelta(days=1)
    nav=pd.concat([pd.DataFrame(1.,index=[anchor],columns=series),nav])
    for k,l,c in zip(series,labels,colors):
        ax.plot(nav.index,nav[k],color=c,lw=2.0 if k==rule else 1.35,ls='--' if k=='原四象限反切' else '-',label=f'{l}  {nav[k].iat[-1]:.2f}')
    ax.set_xlim(anchor,idx[-1]+pd.Timedelta(days=5))
    if begin=='2016':
        ax.set_yscale('log'); ax.yaxis.set_major_locator(FixedLocator([1,2,4,8,16,32]));ax.yaxis.set_minor_locator(NullLocator())
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x,pos:f'{x:g}'))
        ax.xaxis.set_major_locator(YearLocator(2));ax.xaxis.set_major_formatter(DateFormatter('%Y'))
    else:
        ax.xaxis.set_major_locator(MonthLocator(bymonth=[1,7]));ax.xaxis.set_major_formatter(DateFormatter('%Y-%m'))
    ax.set_title(begin+' 年以来'+('（对数刻度）' if begin=='2016' else ''),loc='left',fontsize=14,pad=8)
    ax.tick_params(axis='x',labelsize=9);ax.set_ylabel('净值（期初为 1）');ax.grid(axis='y',alpha=.22)
    ax.legend(loc='upper left',fontsize=9,frameon=False)
fig.text(.074,.06,'两段分别从净值 1 起算。图例数字为期末净值。T 日收盘确认，T+1 收盘执行；IC／IM 合约单边成本 3 个基点，含换月。',fontsize=10.4,color='#506269')
fig.savefig(out/'牛熊切换净值.png',dpi=148)
plt.close(fig)
q=pd.read_csv(out/'牛熊绩效.csv')
for w,year in [('2016年以来','2016'),('2024年以来','2024')]:
    ref=q[(q['窗口']==w)&(q['判别指数']=='中证全指')&(q['判法']=='20%反转')&(q['策略']=='牛用现役·熊用挑战者')].iloc[0]
    r=net.loc[year:,rule]
    assert np.isclose(ref['期末净值'],(1+r).prod()) and np.isclose(ref['夏普'],sharpe(r))
delta=(net[rule]-net['固定现役']).loc['2024':]
print('Recent top 3 incremental days share',delta.nlargest(3).sum()/delta.sum(),delta.nlargest(3).round(4).to_dict())
assert len(q)==(5*5*2+4)*4
with pd.ExcelFile(out/'牛熊切换期货回测.xlsx') as book: print(book.sheet_names)
