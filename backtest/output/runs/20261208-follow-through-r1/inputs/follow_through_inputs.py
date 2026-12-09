"""Freeze daily aggregates and index bars for the A-share follow-through study."""
import argparse
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from backtest.data import _connect
from signals.common.config import load_db_config

CODES = ("000300.SH", "000905.SH", "000852.SH")
START, END = "2014-01-02", "2026-12-08"
WARMUP = "2013-01-01"

# Code ranges are disjoint, so a stock's price history is never split.
BREADTH_SQL = """
WITH traded AS (
  SELECT trade_date, ts_code, close, pre_close,
         CASE WHEN adj_factor > 0 THEN (close * adj_factor)::float8 END AS px
  FROM stock_selector.stock_daily_price
  WHERE ts_code >= %s AND ts_code < %s AND right(ts_code,3) = %s
    AND length(ts_code) = 9 AND trade_date BETWEEN %s AND %s
    AND volume > 0 AND close > 0 AND pre_close > 0
), features AS (
  SELECT *, count(px) OVER w20 AS n20, min(px) OVER w20 AS low20,
         count(px) OVER w200 AS n200, avg(px) OVER w200 AS ma200
  FROM traded
  WINDOW w20 AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
         w200 AS (PARTITION BY ts_code ORDER BY trade_date ROWS BETWEEN 199 PRECEDING AND CURRENT ROW)
)
SELECT trade_date AS day, count(*) AS active, count(px) AS adjusted,
       count(*) FILTER (WHERE close > pre_close) AS advances,
       count(*) FILTER (WHERE close < pre_close) AS declines,
       count(*) FILTER (WHERE close = pre_close) AS flat,
       count(*) FILTER (WHERE n20 = 20) AS eligible20,
       count(*) FILTER (WHERE n20 = 20 AND px <= low20) AS lows20,
       count(*) FILTER (WHERE n200 = 200) AS eligible200,
       count(*) FILTER (WHERE n200 = 200 AND px > ma200) AS above200
FROM features GROUP BY trade_date ORDER BY trade_date
"""


def fetch_frame(cursor, sql, params):
    cursor.execute(sql, params)
    return pd.DataFrame(cursor.fetchall(), columns=[col.name for col in cursor.description])


def freeze(output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp, closing(_connect(load_db_config())) as conn:
        folder = Path(tmp) / "inputs"
        folder.mkdir()
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("SET LOCAL work_mem = '32MB'")
            cur.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            cur.execute("SELECT current_setting('transaction_read_only'), transaction_timestamp()")
            readonly, stamp = cur.fetchone()
            if readonly != "on":
                raise RuntimeError("read-only transaction required")
            bars = fetch_frame(cur, """
                SELECT index_code AS code,trade_date AS day,open,high,low,close,volume
                FROM stock_selector.index_daily WHERE index_code=ANY(%s)
                AND trade_date BETWEEN %s AND %s ORDER BY index_code,trade_date
            """, (list(CODES), START, END))
            bars.to_csv(folder / "bars.csv", index=False)
            calendar = fetch_frame(cur, """
                SELECT calendar_date AS day,sfe AS is_open FROM public.trading_calendar
                WHERE calendar_date BETWEEN %s AND %s AND deleted_at IS NULL ORDER BY 1
            """, (WARMUP, END))
            calendar.to_csv(folder / "calendar.csv", index=False)
            total = None
            for board, exchange in (("00", ".SZ"), ("30", ".SZ"), ("60", ".SH"), ("68", ".SH")):
                for digit in range(10):
                    first = board + str(digit)
                    last = f"{int(first) + 1:03d}"
                    batch = fetch_frame(cur, BREADTH_SQL, (first, last, exchange, WARMUP, END))
                    if not batch.empty:
                        counts = batch.set_index("day")
                        total = counts if total is None else total.add(counts, fill_value=0)
                print(f"aggregated {board}xxxx{exchange}", flush=True)
            if total is None:
                raise ValueError("no stock prices")
            total.sort_index().astype("int64").to_csv(folder / "counts.csv")
        (folder / "snapshot.json").write_text(json.dumps(dict(
            transaction_time=stamp.isoformat(), read_only=True, start=START, end=END,
            warmup=WARMUP, codes=CODES, sources=["stock_selector.index_daily",
            "stock_selector.stock_daily_price", "public.trading_calendar.sfe"],
            historical_vintage="retrospective single snapshot",
        ), indent=2) + "\n")
        folder.rename(output)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    freeze(cli.parse_args().output)
