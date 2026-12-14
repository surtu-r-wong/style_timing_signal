"""按季度冻结当日有成交的 A 股收益，以及月末流通市值与已公告行业归属。"""
from contextlib import closing
from io import StringIO
from pathlib import Path
import json

import numpy as np
import pandas as pd

from backtest.data import _connect
from backtest.industry_hierarchy_inputs import OFFICE
from signals.common.config import load_db_config

OUT = Path(__file__).resolve().parent
INPUT = OUT / "inputs"
CAL = pd.DatetimeIndex(pd.read_csv(OUT.parent / "20261208-industry-cycle-r2/inputs/incumbents.csv",
                                   usecols=["date"], parse_dates=["date"]).date)
PATTERN = "^(6[0-9]{5}[.]SH|(0|3)[0-9]{5}[.]SZ|[0-9]{6}[.]BJ)$"


def freeze():
    INPUT.mkdir(exist_ok=True)
    with closing(_connect(load_db_config())) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("select current_setting('transaction_read_only'),transaction_timestamp()")
            flag, stamp = cur.fetchone()
            assert flag == "on"
            month_ends = CAL[:-1][CAL[:-1].to_period("M") != CAL[1:].to_period("M")]
            cur.execute("""select trade_date,ts_code,circ_mv::float8 from stock_selector.stock_indicator
                           where trade_date=any(%s::date[]) and circ_mv>0 and ts_code ~ %s""",
                        ([t.date() for t in month_ends], PATTERN))
            cap = pd.DataFrame(cur.fetchall(), columns=["date","code","cap"])
            cap["date"] = pd.to_datetime(cap.date)
            cap.pivot(index="date", columns="code", values="cap").to_parquet(INPUT/"月末流通市值.parquet")
            del cap
            for q, ds in CAL.to_series().groupby(CAL.to_period("Q")):
                buf = StringIO()
                qry = cur.mogrify("""copy (select trade_date,ts_code,close::float8/pre_close::float8-1
                    from stock_selector.stock_daily_price where trade_date between %s and %s and
                    close>0 and pre_close>0 and volume>0 and ts_code ~ %s) to stdout with csv""",
                                   (ds.iat[0].date(),ds.iat[-1].date(),PATTERN))
                cur.copy_expert(qry.decode(),buf)
                buf.seek(0)
                rows = pd.read_csv(buf,names=["date","code","ret"],parse_dates=["date"])
                assert rows.date.isin(ds).all() and np.isfinite(rows.ret).all() and rows.ret.gt(-1).all()
                rows.pivot(index="date",columns="code",values="ret").reindex(ds).to_parquet(INPUT/f"收益{q}.parquet")
                if q.quarter == 4:
                    print(q, flush=True)
    cni = pd.read_csv(OFFICE/"cni_announced_members.csv.gz",dtype=str)
    cni["usable"] = pd.to_datetime(cni[["effective_date","conservative_available_date"]].max(axis=1))
    cni[["usable","stock_code","l1"]].to_parquet(INPUT/"国证一级历史名单.parquet",index=False)
    (INPUT/"snapshot.json").write_text(json.dumps({"from":str(CAL[0].date()),"to":str(CAL[-1].date()),
        "database_snapshot":stamp.isoformat(),"source":["stock_selector.stock_daily_price","stock_selector.stock_indicator",
        "office cni_announced_members.csv.gz"],"return":"positive volume/close/pre_close, close / pre_close - 1"},
        ensure_ascii=False,indent=2))

if __name__ == "__main__":
    freeze()
