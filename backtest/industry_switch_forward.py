"""Append one timely 20% industry-switch paper decision. No orders or notifications."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from backtest.data import _connect
from backtest.industry_cycle import futures_market
from backtest.industry_switch import (BASE, BREADTH, CUTOFF, INDEX, INDUSTRIES, PLAN, ROOT,
                                      confirmed_regime, industry_signal, select)
from backtest.intraday_flow_pilot import batch_close_ledgers
from backtest.metrics import max_drawdown
from backtest.run_manifest import artifact_record
from signals.common.config import load_db_config

OUT = ROOT / "backtest/output/forward/20261213-industry-switch"
TZ = "Asia/Shanghai"
PANEL = INDUSTRIES / "CITIC_L1-2020.parquet"
INDEX_FILE = BREADTH / "index_closes.parquet"
ANCHOR = BASE / "closes.csv.gz"
EW = ROOT / "output/recommended/equal_weight_symmetric.csv"
PROTOCOL = [PLAN, PANEL, INDEX_FILE, ANCHOR, Path(__file__).resolve(),
            ROOT / "backtest/industry_switch.py", ROOT / "backtest/industry_hierarchy_cycle.py",
            ROOT / "signals/equal_weight/generate_signal.py", ROOT / "backtest/industry_cycle.py",
            ROOT / "backtest/intraday_flow_pilot.py", ROOT / "backtest/data.py",
            ROOT / "backtest/metrics.py"]


def encoded(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(encoded(data)).hexdigest()


def put_once(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=path.parent) as f:
        f.write(encoded(data))
        f.flush()
        os.fsync(f.fileno())
        try:
            os.link(f.name, path)
        except FileExistsError:
            return False
    return True


def freeze(out):
    protocol = {"cutoff": CUTOFF, "bear_drawdown": .20, "bull_rebound": .20,
                "industry": "CITIC_L1-2020", "lookback": 252, "size": 8,
                "factor": [20, 40, 5], "cost_bps": 3, "fill": "T+1 close",
                "files": [artifact_record(p, ROOT) for p in PROTOCOL]}
    path = out / "protocol.json"
    put_once(path, protocol)
    if json.loads(path.read_text()) != protocol:
        raise ValueError("frozen specification, code or base data changed; no new entry")
    return digest(protocol)


def close_time(day):
    return pd.Timestamp(day).tz_localize(TZ) + pd.Timedelta(hours=15)


def timely(day, fill, now):
    return close_time(day) <= now < close_time(fill)


def read_snapshot(now, codes):
    today = now.tz_localize(None).normalize()
    through = today if now >= close_time(today) else today - pd.Timedelta(days=1)
    with closing(_connect(load_db_config())) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as q:
            q.execute("SET LOCAL statement_timeout='30s'")
            q.execute("""SELECT calendar_date,sfe FROM public.trading_calendar
                WHERE calendar_date BETWEEN %s AND %s AND deleted_at IS NULL ORDER BY 1""",
                      (CUTOFF, (today + pd.Timedelta(days=35)).date()))
            cal = pd.DataFrame(q.fetchall(), columns=["date", "open"])
            cal.date = pd.to_datetime(cal.date)
            if (cal.empty or cal.open.isna().any()
                    or not pd.DatetimeIndex(cal.date).equals(pd.date_range(CUTOFF, cal.date.max()))):
                raise ValueError("incomplete trading calendar")
            sessions = pd.DatetimeIndex(cal.loc[cal.open, "date"])
            elapsed = sessions[sessions <= through]
            if len(elapsed) < 2 or len(elapsed) >= len(sessions):
                raise ValueError("no completed post-cutoff day or next fill session")
            day, fill = elapsed[-1], sessions[len(elapsed)]
            q.execute("""SELECT trade_date,index_code,close::float8 FROM stock_selector.index_daily
                WHERE index_code=ANY(%s) AND trade_date BETWEEN %s AND %s ORDER BY 1,2""",
                      (codes, CUTOFF, day.date()))
            quotes = pd.DataFrame(q.fetchall(), columns=["date", "code", "close"])
            quotes.date = pd.to_datetime(quotes.date)
            px = quotes.pivot(index="date", columns="code", values="close").reindex(columns=codes)
            if (not px.index.equals(elapsed) or not np.isfinite(px).all().all() or (px <= 0).any().any()):
                raise ValueError("incomplete post-cutoff index closes")
            q.execute("""SELECT symbol,close::float8,oi::float8 FROM public.futures_daily
                WHERE trade_date=%s AND symbol ~ '^(IC|IM)[0-9]{4}([.]CFE)?$' ORDER BY symbol""",
                      (day.date(),))
            contracts = pd.DataFrame(q.fetchall(), columns=["symbol", "close", "oi"])
            if (contracts.symbol.duplicated().any() or not contracts.close.gt(0).all()
                    or not contracts.oi.ge(0).all()
                    or any(contracts.symbol.str.startswith(g).sum() < 4 for g in ("IC", "IM"))):
                raise ValueError("incomplete IC/IM quotes")
    return px, fill, contracts.to_dict("records")


def decision(px, incumbent, panel, index):
    day = px.index[-1]
    anchor = pd.read_csv(ANCHOR, index_col="date", parse_dates=True)
    if px.index[0] != pd.Timestamp(CUTOFF) or panel.index[-1] != px.index[0] or index.index[-1] != px.index[0]:
        raise ValueError("wrong frozen history")
    np.testing.assert_allclose(px.iloc[0][panel.columns], anchor.loc[CUTOFF, panel.columns], atol=1e-8, rtol=0)
    np.testing.assert_allclose(px[INDEX].iloc[0], index.iloc[-1], atol=1e-8, rtol=0)
    path = pd.concat([index, px[INDEX].iloc[1:]])
    state = confirmed_regime(path)
    returns = pd.concat([panel, px[panel.columns].pct_change(fill_method=None).iloc[1:]])
    signals, rosters = industry_signal(returns)
    dates = px.index[-1:]
    target = select(state.loc[dates], incumbent.reindex(dates), signals.industry.loc[dates])
    last = signals.loc[day]
    roster = rosters.get(day.to_period("M"), {})
    streak = signals.top.tail(4) > signals.stable.tail(4)
    return {"day": str(day.date()), "bull": int(state.at[day]), "ew": int(incumbent.at[day]),
            "industry": None if pd.isna(last.industry) else int(last.industry),
            "score": None if pd.isna(last.score) else float(last.score), "switch": int(target.at[day]),
            "industry_flip": bool(last.industry == 1 and signals.industry.iloc[-2] == -1),
            "four_wins": bool(streak.all()), "top": roster.get("top"), "stable": roster.get("stable")}


def read_records(out, key):
    rows = []
    previous = None
    for file in sorted((out / "records").glob("*.json")):
        row = json.loads(file.read_text())
        checksum = row.pop("sha256")
        if (digest(row) != checksum or row["protocol"] != key or file.stem != row["day"]
                or row["previous"] != previous
                or not timely(row["day"], row["fill"], pd.Timestamp(row["recorded_at"]))):
            raise ValueError(f"invalid decision {file.stem}")
        previous = checksum
        rows.append(row)
    return rows


def capture(out, key):
    now = pd.Timestamp.now(tz=TZ)
    panel = pd.read_parquet(PANEL)
    index = pd.read_parquet(INDEX_FILE)[INDEX]
    px, fill, contracts = read_snapshot(now, [INDEX, *panel.columns])
    day = px.index[-1]
    dest = out / "records" / f"{day.date()}.json"
    if dest.exists():
        return
    ew = pd.read_csv(EW, index_col="date", parse_dates=True).position
    if not ew.index.is_unique or day not in ew.index:
        raise ValueError("published EW position not yet available")
    row = decision(px, ew, panel, index)
    # Keep only incremental closes, including any intervening days missed.
    # Bridge prices warm up the rule but never create prior decisions.
    quotes = {str(t.date()): r.to_dict() for t, r in px.iterrows()}
    earlier = read_records(out, key)
    for record in earlier:
        for t, r in record["closes"].items():
            if quotes.pop(t, None) != r:
                raise ValueError(f"post-cutoff price revision on {t}")
    stamp = pd.Timestamp.now(tz=TZ)
    if not timely(day, fill, stamp):
        raise ValueError("outside capture window")
    row.update(fill=str(fill.date()), recorded_at=stamp.isoformat(), protocol=key,
               contracts=contracts, closes=quotes, previous=digest(earlier[-1]) if earlier else None)
    put_once(dest, {**row, "sha256": digest(row)})

def score_segment(rows):
    dates = pd.DatetimeIndex([r["day"] for r in rows], name="date")
    result = {"first": rows[0]["day"], "last": rows[-1]["day"], "decisions": len(rows),
              "fills": len(rows) - 1, "marked_days": max(0, len(rows) - 2),
              "opposite": sum(r["switch"] != r["ew"] for r in rows)}
    if len(rows) < 2:
        return result
    contracts = pd.DataFrame([dict(quote, date=t) for t, row in zip(dates, rows)
                              for quote in row["contracts"]])
    market = futures_market(contracts, dates)
    orders = pd.DataFrame([{k: r[k] for k in ("ew", "switch")} for r in rows], index=dates)
    books = batch_close_ledgers(market, orders, cost_bps=3.)
    for k, b in books.items():
        result[k] = {"nav": float(b.equity.iloc[-1]), "max_drawdown": max_drawdown(b.ret)}
    result["mean_daily_gap"] = float((books["switch"].ret - books["ew"].ret).iloc[1:].mean())
    return result


def score(rows):
    segments = []
    for row in rows:
        if not segments or segments[-1][-1]["fill"] != row["day"]:
            segments.append([])
        segments[-1].append(row)
    return {"records": len(rows), "interruptions": max(0, len(segments)-1),
            "segments": [score_segment(s) for s in segments],
            "latest": {k: rows[-1][k] for k in ("day", "fill", "bull", "ew", "industry", "score",
                                                "switch", "industry_flip", "four_wins")} if rows else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["capture", "score"])
    args = parser.parse_args()
    if args.action == "score" and not (OUT / "protocol.json").exists():
        raise FileNotFoundError("capture must freeze the protocol first")
    key = freeze(OUT)
    if args.action == "capture":
        capture(OUT, key)
    print(json.dumps(score(read_records(OUT, key)), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
