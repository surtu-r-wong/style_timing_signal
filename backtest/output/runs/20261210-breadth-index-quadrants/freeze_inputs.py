"""Freeze only local aggregate breadth and index closes from a read-only database snapshot."""
from contextlib import closing
from io import StringIO
from pathlib import Path
import json
import numpy as np
import pandas as pd
from backtest.data import _connect
from signals.common.config import load_db_config

OUT=Path(__file__).resolve().parent
RUNS=OUT.parent
START,END='2014-01-01','2026-12-08'
CODES=['000985.CSI','000300.SH','000905.SH','000852.SH']
HORIZONS=[1,5,20]
calendar=pd.read_csv(RUNS/'20261208-industry-cycle-r2/inputs/incumbents.csv',usecols=['date'],parse_dates=['date']).date
calendar=pd.DatetimeIndex(calendar[(calendar>=START)&(calendar<=END)])
def freeze():
    pieces=[]
    previous=pd.DataFrame(dtype=float)
    with closing(_connect(load_db_config())) as con:
        con.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with con.cursor() as cur:
            cur.execute("SELECT current_setting('transaction_read_only'),transaction_timestamp()")
            flag, stamp=cur.fetchone()
            assert flag=='on'
            cur.execute("SELECT trade_date,index_code,close::float8 FROM stock_selector.index_daily WHERE index_code=ANY(%s) AND trade_date BETWEEN %s AND %s AND close>0 ORDER BY 1,2",(CODES,START,END))
            df=pd.DataFrame(cur.fetchall(),columns=['day','code','close'])
            df['day']=pd.to_datetime(df.day)
            px=df.pivot(index='day',columns='code',values='close').reindex(calendar)[CODES]
            assert not px.isna().any().any() and px.index.is_unique
            for quarter, ds in pd.Series(calendar,index=calendar).groupby(calendar.to_period('Q')):
                out=StringIO()
                stmt=cur.mogrify("""COPY (
                    SELECT trade_date,ts_code,(close::float8 / pre_close::float8)
                    FROM stock_selector.stock_daily_price
                    WHERE trade_date BETWEEN %s AND %s AND volume>0 AND close>0 AND pre_close>0
                      AND ts_code ~ '^(6[0-9]{5}[.]SH|(0|3)[0-9]{5}[.]SZ|[0-9]{6}[.]BJ)$'
                ) TO STDOUT WITH CSV""",(ds.iat[0].date(),ds.iat[-1].date()))
                cur.copy_expert(stmt.decode(),out)
                out.seek(0)
                rows=pd.read_csv(out,names=['date','code','gross'],dtype={'code':str},parse_dates=['date'])
                assert rows.date.isin(ds).all() and np.isfinite(rows.gross).all() and (rows.gross>0).all()
                current=rows.pivot(index='date',columns='code',values='gross').reindex(ds)
                z=pd.concat([previous,current])
                valid=z.notna()
                assert z.index.is_unique and z.index.is_monotonic_increasing
                log=np.log(z).fillna(0)
                stock_daily=z.where(valid.shift(1,fill_value=False)).mean(axis=1)-1
                result=pd.DataFrame({'当日有成交的A股':valid.sum(axis=1),'每日个股等权收益':stock_daily})
                for h in HORIZONS:
                    # Restarts after suspensions use the traded session's own reference close.
                    eligible=valid & valid.shift(h,fill_value=False)
                    complete=eligible & valid.rolling(h+1,min_periods=h+1).sum().eq(h+1)
                    total=log.rolling(h,min_periods=h).sum()
                    for method,mask in [('端点',eligible),('连续',complete)]:
                        result[f'{method}{h}_可比']=mask.sum(axis=1)
                        result[f'{method}{h}_上涨']=(total.gt(1e-12)&mask).sum(axis=1)
                        result[f'{method}{h}_下跌']=(total.lt(-1e-12)&mask).sum(axis=1)
                pieces.append(result.reindex(ds).copy())
                previous=z.iloc[-max(HORIZONS):].copy()
                if quarter.quarter==4: print(int(quarter.year),flush=True)
    breadth=pd.concat(pieces)
    assert breadth.index.equals(calendar)
    for h in HORIZONS:
        for method in ['端点','连续']:
            p=method+str(h)
            assert (breadth[p+'_上涨']+breadth[p+'_下跌']<=breadth[p+'_可比']).all()
    assert breadth.loc['2015':,'端点20_可比'].min()>1000
    # OHLC baseline frozen on the prior research cutoff supplies an independent date/level check.
    other=pd.read_csv(RUNS/'20261208-follow-through-r1/inputs/bars.csv',parse_dates=['day']).pivot(index='day',columns='code',values='close')
    np.testing.assert_allclose(px[other.columns].loc[other.index],other,atol=1e-6,rtol=1e-9)
    px.to_parquet(OUT/'index_closes.parquet')
    breadth.to_parquet(OUT/'stock_breadth.parquet')
    (OUT/'snapshot.json').write_text(json.dumps({'read_only':True,'snapshot':stamp.isoformat(),'start':START,'end':END,'codes':CODES,'stock_source':'stock_selector.stock_daily_price','index_source':'stock_selector.index_daily'},ensure_ascii=False,indent=2))
    print('Frozen',len(px),breadth.loc['2016':,'端点20_可比'].agg(['min','median','max']).to_dict(),flush=True)
if __name__=='__main__': freeze()
