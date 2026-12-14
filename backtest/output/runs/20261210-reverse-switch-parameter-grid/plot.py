"""Show lookback and breadth sensitivity at the original index threshold and confirmation."""
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.colors import LinearSegmentedColormap

out=Path(__file__).resolve().parent
grid=pd.read_csv(out/'parameter_grid.csv')
data=grid[(grid['窗口']=='近期') & (grid['指数门槛%']==0) & (grid['确认日']==1)]
plt.rcParams.update({'font.family':font_manager.FontProperties(fname='/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').get_name(),'axes.unicode_minus':False})
fig,axes=plt.subplots(1,2,figsize=(13.3,6.75))
fig.subplots_adjust(left=.105,right=.973,top=.75,bottom=.15,wspace=.24)
fig.text(.068,.932,'回看期和个股门槛如何影响反向切换',fontsize=22,fontweight='bold',color='#1d333b')
fig.text(.069,.852,'2024-01-02 至 2026-12-08，710 个交易日　｜　中证全指涨跌门槛固定为 0%，当天确认',fontsize=12,color='#455d66')
for ax,field,title,colors in zip(axes,['夏普','换信号次数'],['扣费夏普','更换信号来源的次数'],[['#f4f6ef','#99c6be','#075e61'],['#faf4e8','#e6b681','#a24727']]):
    tab=data.pivot(index='回看日',columns='个股门槛%',values=field)
    val=tab.to_numpy()
    im=ax.imshow(val,cmap=LinearSegmentedColormap.from_list('grid',colors),aspect='auto')
    ax.set_title(title,loc='left',pad=10,fontsize=14)
    ax.set_xticks(range(len(tab.columns)),[f'{p:g}%' for p in tab.columns])
    ax.set_yticks(range(len(tab)),[f'{h} 日' for h in tab.index])
    ax.set_xlabel('个股上涨或下跌比例门槛',labelpad=7)
    if field=='夏普':ax.set_ylabel('共同回看期',labelpad=7)
    for i in range(len(tab.index)):
        for j in range(len(tab.columns)):
            text=f'{val[i,j]:.2f}' if field=='夏普' else f'{val[i,j]:.0f}'
            ax.text(j,i,text,ha='center',va='center',fontsize=10.5,color='white' if im.norm(val[i,j])>.72 else '#183037')
    ax.add_patch(plt.Rectangle((tab.columns.get_loc(50)-.48,tab.index.get_loc(20)-.48),.96,.96,fill=False,edgecolor='#182d39',lw=2.2))
    ax.tick_params(length=0)
    for sp in ax.spines.values(): sp.set_visible(False)
fig.text(.068,.05,'黑框为原参数。换信号仅计来源改变；是否翻转多空取决于当日两条信号。其余门槛、确认天数与完整历史见工作簿。',fontsize=10.2,color='#455d66')
fig.savefig(out/'回看期与多数门槛.png',dpi=150)
plt.close(fig)
