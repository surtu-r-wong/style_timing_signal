"""Read-only supplement for the frozen 2026-12-08 industry and stock panels."""

import argparse
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from backtest.data import _connect
from backtest.run_manifest import write_manifest, artifact_record
from signals.common.config import load_db_config

CODES = {"000905.SH": 500, "000852.SH": 1000}
END = "2026-12-08"


def rows(cur, sql, args, names):
    buf = StringIO()
    cur.copy_expert(
        cur.mogrify("COPY (" + sql + ") TO STDOUT WITH CSV", args).decode(), buf
    )
    buf.seek(0)
    return pd.read_csv(buf, names=names.split(), parse_dates=["date"])


def freeze(dest):
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(exist_ok=True, parents=True)
    with (
        TemporaryDirectory(dir=dest.parent) as tmp,
        closing(_connect(load_db_config())) as conn,
    ):
        folder = Path(tmp)
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_setting('transaction_read_only'), transaction_timestamp()"
            )
            mode, stamp = cur.fetchone()
            if mode != "on":
                raise RuntimeError("read-only snapshot required")
            cur.execute("SET LOCAL statement_timeout='90s'")
            members = rows(
                cur,
                """SELECT effective_date, index_code, ts_code, weight::float8
                FROM stock_selector.index_constituent WHERE index_code=ANY(%s)
                AND effective_date BETWEEN '2014-11-01' AND %s ORDER BY 1,2,3""",
                (list(CODES), END),
                "date idx code w",
            )
            members.to_parquet(folder / "members.parquet", index=False)
            ids = sorted(members.code.unique())
            cash = rows(
                cur,
                """SELECT ex_date, ts_code, sum(cash_dividend_per_share)::float8
                FROM stock_selector.stock_dividend_event WHERE event_stage='implementation'
                AND ex_date BETWEEN '2014-11-01' AND %s AND cash_dividend_per_share>0
                AND ts_code=ANY(%s) GROUP BY 1,2 ORDER BY 1,2""",
                (END, ids),
                "date code cash",
            )
            exits = rows(
                cur,
                """SELECT delist_date, ts_code FROM stock_selector.stock_meta
                WHERE ts_code=ANY(%s) AND delist_date BETWEEN '2014-11-01' AND %s ORDER BY 1,2""",
                (ids, END),
                "date code",
            )
            exits.to_parquet(folder / "exits.parquet", index=False)
            # Only retain possible ex-dates. The quarterly files already have close/pre_close.
            last = pd.Series(dtype=float)
            changes = []
            for year in range(2014, 2027):
                block = rows(
                    cur,
                    """SELECT trade_date,ts_code,close::float8,pre_close::float8
                    FROM stock_selector.stock_daily_price WHERE ts_code=ANY(%s)
                    AND trade_date BETWEEN %s AND %s AND volume>0 AND close>0 AND pre_close>0""",
                    (
                        ids,
                        max(f"{year}-01-01", "2014-11-01"),
                        min(f"{year}-12-31", END),
                    ),
                    "date code close ref",
                ).sort_values(["code", "date"])
                if block.duplicated(["code", "date"]).any():
                    raise ValueError("duplicate stock quotes")
                grouped = block.groupby("code").close
                block["prev"] = grouped.shift().fillna(block.code.map(last))
                last = grouped.last().combine_first(last)
                changes.append(
                    block.loc[
                        (block.prev - block.ref).abs() > 0.005,
                        ["date", "code", "ref", "prev"],
                    ]
                )
                print(year, len(block), len(changes[-1]), flush=True)
            actions = pd.concat(changes).merge(
                cash, on=["date", "code"], how="outer", validate="1:1"
            )
            actions.sort_values(["date", "code"]).to_parquet(
                folder / "actions.parquet", index=False
            )
        write_manifest(
            folder,
            dict(
                readonly=True,
                timestamp=stamp.isoformat(),
                through=END,
                tables=[
                    "stock_selector." + x
                    for x in (
                        "index_constituent",
                        "stock_daily_price",
                        "stock_dividend_event",
                        "stock_meta",
                    )
                ],
                outputs=[artifact_record(p, folder) for p in sorted(folder.iterdir())],
            ),
        )
        folder.rename(dest)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("dest", type=Path)
    freeze(cli.parse_args().dest)
