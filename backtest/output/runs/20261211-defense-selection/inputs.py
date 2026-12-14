from pathlib import Path
from contextlib import closing
from io import StringIO
import numpy as np
import pandas as pd
from backtest.data import _connect
from signals.common.config import load_db_config

OUT = Path(__file__).resolve().parent
RUNS = OUT.parent
PAT = "^(6[0-9]{5}[.]SH|(0|3)[0-9]{5}[.]SZ|[0-9]{6}[.]BJ)$"


def copy_frame(cur, query, args, names, dates):
    buf = StringIO()
    cur.copy_expert(cur.mogrify("copy ("+query+") to stdout with csv",args).decode(),buf)
    buf.seek(0)
    return pd.read_csv(buf,names=names,parse_dates=dates)


def main():
    cal = pd.DatetimeIndex(pd.read_csv(RUNS/"20261208-industry-cycle-r2/inputs/incumbents.csv",usecols=["date"],parse_dates=["date"]).date)
    caps = pd.read_parquet(RUNS/"20261211-stock-cycle/inputs/月末流通市值.parquet")
    monthends = cal[:-1][cal[:-1].to_period("M") != cal[1:].to_period("M")]
    with closing(_connect(load_db_config())) as con:
        con.set_session(readonly=True,isolation_level="REPEATABLE READ")
        with con.cursor() as c:
            member = copy_frame(c,"""select effective_date,ts_code,level_1_name from
             (select *,lag(level_1_name) over(partition by ts_code order by effective_date) as prev
              from stock_selector.industry_classification where classification_type='CITIC'
              and ts_code ~ %s and effective_date<=%s) x where level_1_name is distinct from prev""",
              (PAT,cal[-1].date()),["date","code","industry"],["date"])
            membership = member.assign(industry=member.industry.fillna("-")).pivot(
                index="date",columns="code",values="industry").reindex(
                member.date.drop_duplicates().sort_values().tolist())
            membership = membership.reindex(membership.index.union(monthends)).sort_index().ffill().loc[monthends].replace("-",np.nan)
            membership.to_parquet(OUT/"月末行业.parquet")
            div = copy_frame(c,"""select distinct ts_code,ex_date from stock_selector.stock_dividend_event
             where ts_code ~ %s and event_stage='implementation' and cash_dividend_per_share>0
             and ex_date between '2019-03-04' and %s""",(PAT,cal[-1].date()),["stock","date"],["date"])
            div.to_parquet(OUT/"现金除息.parquet",index=False)
            fin = copy_frame(c,"""select f.ts_code,f.end_date,fd.first_disclosure_date,f.statement_type,
               coalesce(f.data->>'A001000000',f.data->>'tot_assets'),
               coalesce(f.data->>'A003000000',f.data->>'tot_equity'),
               coalesce(f.data->>'B002000000',f.data->>'net_profit_is'),
               coalesce(f.data->>'C001000000',f.data->>'net_cash_flows_oper_act',f.data->>'operatecashflow_ttm2')
             from stock_selector.stock_financial f join stock_selector.stock_first_disclosure fd
             on fd.ts_code=f.ts_code and fd.end_date=f.end_date and fd.quality='ok'
             and fd.first_disclosure_date>=f.end_date and fd.first_disclosure_date<=%s
             where f.ts_code ~ %s and f.end_date=any(%s::date[]) and f.statement_type
             in ('balance','income','cashflow_direct','cashflow')""",
             (cal[-1].date(),PAT,[f"{i}-12-31" for i in range(2009,2026)]),
             ["code","end","known","statement","assets","equity","earn","cfo"],["end","known"])
            values=["assets","equity","earn","cfo"]
            for col in values:
                fin[col]=pd.to_numeric(fin[col],errors="coerce")
            group=fin.groupby(["code","end","known"])[values]
            fin=group.first().mask(group.nunique()>1).reset_index()
            fin.to_parquet(OUT/"首披年报.parquet",index=False)
            print("financial data",len(fin),len(div),flush=True)
            turnover,coverage=[],[]
            lastclose=pd.Series(dtype=float)
            days=cal[cal>="2015-01-01"]
            for quarter,qdays in days.to_series().groupby(days.to_period("Q")):
                quotes=copy_frame(c,"""select trade_date,ts_code,close::float8,pre_close::float8,
                    volume::float8,amount::float8 from stock_selector.stock_daily_price
                    where ts_code ~ %s and trade_date between %s and %s and close>0""",
                    (PAT,qdays.iat[0].date(),qdays.iat[-1].date()),
                    ["date","code","close","prev","vol","amount"],["date"])
                for _, block in quotes.groupby(quotes.date.dt.to_period("M"),sort=True):
                    first,last=block.date.min(),block.date.max()
                    anchor=cal[cal.get_loc(first)-1]
                    if anchor in caps.index:
                        floatshares=(caps.loc[anchor]/lastclose).rename("floatshares").dropna()
                        mapping=membership.loc[anchor].rename("industry").dropna()
                        x=block.join(floatshares,on="code").join(mapping,on="code").dropna(subset=["floatshares","industry","prev","vol"])
                        # Tushare volume in lots / amount in thousands; yuan/share feeds have ratio near 1.
                        ratio=x.amount/(x.vol*x.close)
                        lot=ratio.between(.045,.22)
                        share=ratio.between(.45,2.2)
                        ok=(lot|share|x.vol.eq(0)) & x.prev.gt(0)
                        coverage.append([last,int(len(x)),int(ok.sum()),int(lot.sum()),int(share.sum())])
                        if ok.mean()<.97:
                            raise ValueError(f"volume units {last} {ok.mean()}")
                        x=x.loc[ok].copy()
                        x["traded"]=x.vol*np.where(lot[ok],100.,1.)*x.prev
                        x["base"]=x.floatshares*x.prev
                        t=x.groupby(["date","industry"])[["traded","base"]].sum()
                        turnover.append((t.traded/t.base).unstack())
                    lastclose=block[block.date==last].set_index("code").close
                if quarter.quarter==4: print(quarter,flush=True)
    panel=pd.concat(turnover).sort_index()
    assert panel.index.is_unique and (panel.fillna(0)>=0).all().all()
    panel.to_parquet(OUT/"行业日换手.parquet")
    pd.DataFrame(coverage,columns=["月末","有股本及行业记录","单位核对通过","成交手数记录","成交股数记录"]).to_csv(OUT/"换手覆盖.csv",index=False)

if __name__=="__main__":
    main()
