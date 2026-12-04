"""Freeze and observe paired five-session volatility forecasts from 91stock arrivals."""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from backtest.data import _connect
from signals.common.config import load_db_config

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent / "collector_hub"
OUT = ROOT / "backtest/output/forward/20261204-forum-volatility"
ANCHOR = "29935c901adcde47bb3395586f944347b851125a2ed11218e7a4e5d51e8c9b05"
CUTOFF = pd.Timestamp("2026-11-23")
SCOPES = ["sh000001", "sz399001", "sz399006"]
CODES = ["000905.SH", "000852.SH"]
BASE = ["abs_return", "vol5", "vol20", "price"]
AUG = [*BASE, "sample"]
TZ = "Asia/Shanghai"


def clock():
    return pd.Timestamp.now(tz=TZ)


def close_time(day):
    return pd.Timestamp(day).tz_localize(TZ) + pd.Timedelta(hours=15)


def eligible(day, fill, published, arrived, recorded):
    return close_time(day) <= published <= arrived <= recorded < close_time(fill)


def window(sessions, day):
    i = sessions.get_loc(day)
    if len(sessions) <= i + 6:
        raise ValueError("calendar lacks the sixth subsequent session")
    return sessions[i + 1], sessions[i + 6]


def save_first(path, record):
    """Publish a complete immutable record. Overlapping runs keep the first one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            json.dump(record, tmp, allow_nan=False, sort_keys=True, indent=2)
            tmp.write("\n")
            tmp.close()
            os.link(name, path)
        except FileExistsError:
            pass
        finally:
            name.unlink(missing_ok=True)
    return json.loads(path.read_text())


def snapshot(db, digest=None):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        query = """SELECT sha256, min(imported_at), last_day FROM imports
                   WHERE source='91stock' AND kind='market_bundle'"""
        if digest:
            query += " AND sha256=?"
        row = conn.execute(query + " GROUP BY sha256,last_day ORDER BY last_day DESC, 2 DESC LIMIT 1",
                           (digest,) if digest else ()).fetchone()
    if row is None:
        raise ValueError("no matching archive receipt")
    sha, arrived_at, last_day = row
    raw = (db.parent / "archives" / f"91stock-{sha}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("archive hash mismatch")
    bundle = json.loads(raw)
    meta = dict(sha256=sha, published=bundle["version"], arrived=arrived_at, last_day=last_day)
    if pd.Timestamp(meta["published"]).tzinfo is None or pd.Timestamp(arrived_at).tzinfo is None:
        raise ValueError("archive timestamps require an explicit time zone")
    methods = {"live": "market-90-social-10-v1", "history": "market-only-six-factor-ema-v1"}
    tables = {}
    for section, method in methods.items():
        if bundle[section]["method_version"] != method:
            raise ValueError(f"unexpected {section} method")
        by_scope = {}
        for item in bundle[section]["series"]:
            scope = item["symbol"]
            if scope not in SCOPES:
                continue
            df = pd.DataFrame(item["points"]).set_index("date", verify_integrity=True).sort_index()
            if scope in by_scope or df.index[-1] != last_day:
                raise ValueError("uneven or duplicate archive series")
            if section == "live":
                by_scope[scope] = df.social_sample.where(df.social_available.eq(True))
            else:
                by_scope[scope] = df.score
        tables[section] = pd.DataFrame(by_scope)[SCOPES]
    data = tables["live"].copy()
    data["sample"] = np.log1p(data[SCOPES]).mean(axis=1, skipna=False)
    data["price"] = tables["history"].mean(axis=1, skipna=False)
    data.index = pd.to_datetime(data.index)
    return meta, data


def market_frame(prices, sessions):
    p = prices.reindex(sessions).astype(float)
    daily = p.where(np.isfinite(p) & p.gt(0)).pct_change(fill_method=None).mean(axis=1, skipna=False)
    vol5 = daily.rolling(5).std()
    return pd.DataFrame({"abs_return": daily.abs(), "vol5": vol5, "vol20": daily.rolling(20).std(),
                         "realized": vol5.shift(-6)})


def load_spot_panel(asof):
    start = pd.Timestamp("2025-09-01")
    end = asof.tz_localize(None).normalize()
    through = end if asof >= close_time(end) else end - pd.Timedelta(days=1)
    with closing(_connect(load_db_config())) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as q:
            q.execute("SET LOCAL statement_timeout='30s'")
            q.execute("""SELECT calendar_date,sfe FROM public.trading_calendar
                         WHERE calendar_date BETWEEN %s AND %s AND deleted_at IS NULL ORDER BY 1""",
                      (start.date(), (end + pd.Timedelta(days=35)).date()))
            cal = pd.DataFrame(q.fetchall(), columns=["date", "open"])
            q.execute("""SELECT trade_date,index_code,close FROM stock_selector.index_daily
                         WHERE index_code=ANY(%s) AND trade_date BETWEEN %s AND %s ORDER BY 1,2""",
                      (CODES, start.date(), through.date()))
            quotes = pd.DataFrame(q.fetchall(), columns=["date", "code", "close"])
    cal.date = pd.to_datetime(cal.date)
    if cal.empty or not pd.DatetimeIndex(cal.date).equals(pd.date_range(start, cal.date.max())) or cal.open.isna().any():
        raise ValueError("incomplete trading calendar")
    sessions = pd.DatetimeIndex(cal.loc[cal.open, "date"])
    quotes.date = pd.to_datetime(quotes.date)
    prices = quotes.pivot(index="date", columns="code", values="close").reindex(columns=CODES)
    return prices.reindex(sessions)


def load_market(asof):
    prices = load_spot_panel(asof)
    return market_frame(prices, prices.index)


def freeze(out, market):
    dest = out / "model.json"
    if dest.exists():
        return json.loads(dest.read_text())
    meta, data = snapshot(HUB / "store/sentiment/sentiment.sqlite3", ANCHOR)
    if pd.Timestamp(meta["last_day"]) != CUTOFF:
        raise ValueError("calibration archive end changed")
    last = market.index.get_loc(CUTOFF) - 6
    eligible_days = market.index[(market.index >= data.index.min()) & (market.index <= market.index[last])]
    rows = market.join(data).loc[eligible_days, [*AUG, "realized"]]
    if rows.empty or not np.isfinite(rows.to_numpy()).all():
        raise ValueError("incomplete calibration data")
    weights = {}
    for name, cols in [("base", BASE), ("forum", AUG)]:
        design = np.column_stack([np.ones(len(rows)), rows[cols]])
        weights[name] = np.linalg.lstsq(design, rows.realized, rcond=None)[0].tolist()
    return save_first(dest, {"frozen_at": clock().isoformat(), "training_archive": meta,
                             "last_label_date": str(CUTOFF.date()), "rows": len(rows),
                             "coefficients": weights, "training_csv": rows.to_csv()})


def forecasts(model, row):
    return {key: float(np.r_[1., row[cols].to_numpy(dtype=float)] @ model["coefficients"][key])
            for key, cols in [("base", BASE), ("forum", AUG)]}


def capture(out, model, market, meta, source):
    day = pd.Timestamp(meta["last_day"])
    fill, end = window(market.index, day)
    result = {"day": str(day.date()), "fill": str(fill.date()), "maturity": str(end.date())}
    destination = out / "predictions" / f"{day.date()}.json"
    if destination.exists():
        return dict(result, status="already_recorded")
    now = clock()
    if not eligible(day, fill, pd.Timestamp(meta["published"]), pd.Timestamp(meta["arrived"]), now):
        return dict(result, status="outside_recording_window")
    row = market.join(source).loc[day]
    if not np.isfinite(row[AUG].to_numpy(dtype=float)).all():
        return dict(result, status="missing_signal_inputs")
    record = dict(result, archive=meta, inputs=row[[*SCOPES, *AUG]].to_dict(),
                  model_sha256=hashlib.sha256((out / "model.json").read_bytes()).hexdigest(),
                  predictions=forecasts(model, row))
    now = clock()
    if now >= close_time(fill):
        return dict(result, status="outside_recording_window")
    save_first(destination, dict(record, recorded_at=now.isoformat()))
    return dict(result, status="recorded")


def score(out, market):
    marks = []
    predictions = sorted((out / "predictions").glob("*.json"))
    model_sha = hashlib.sha256((out / "model.json").read_bytes()).hexdigest()
    for path in predictions:
        pred = json.loads(path.read_text())
        if pred["model_sha256"] != model_sha:
            raise ValueError("forecast belongs to another model")
        day = pd.Timestamp(pred["day"])
        fill, end = window(market.index, day)
        if (str(fill.date()), str(end.date())) != (pred["fill"], pred["maturity"]):
            raise ValueError("calendar differs from forecast record")
        dest = out / "outcomes" / path.name
        if dest.exists():
            marks.append(json.loads(dest.read_text()))
        elif clock() >= close_time(end) and np.isfinite(market.loc[day, "realized"]):
            realized = float(market.loc[day, "realized"])
            errors = {k: abs(v - realized) for k, v in pred["predictions"].items()}
            marks.append(save_first(dest, dict(day=pred["day"], maturity=pred["maturity"],
                                               scored_at=clock().isoformat(), realized=realized, errors=errors)))
    result = {"recorded": len(predictions), "scored": len(marks), "pending": len(predictions)-len(marks)}
    if marks:
        mae = pd.DataFrame([m["errors"] for m in marks]).mean()
        result.update(base_mae=mae.base, forum_mae=mae.forum,
                      mae_improvement_pct=(100*(1-mae.forum/mae.base) if mae.base else None))
    return result


def bridge(model, market, source):
    """Describe newly recovered historical dates independently of the forward ledger."""
    data = market.join(source).reindex(source.index[source.index > CUTOFF])
    result = []
    for day, row in data.iterrows():
        fill, end = window(market.index, day)
        item = dict(day=str(day.date()), fill=str(fill.date()), maturity=str(end.date()))
        if np.isfinite(row[AUG]).all():
            item.update(forecasts(model, row))
        if pd.notna(row.realized):
            item["realized"] = row.realized
        result.append(item)
    return result


def historical(market):
    """Reproduce the exploratory expanding fit on the original 271 dates."""
    _, data = snapshot(HUB / "store/sentiment/sentiment.sqlite3", ANCHOR)
    sessions = market.index
    days = sessions[(sessions >= data.index.min()) & (sessions <= CUTOFF)]
    rows = market.join(data).loc[days, [*AUG, "realized"]]
    if not np.isfinite(rows.to_numpy()).all() or not days.equals(data.index):
        raise ValueError("incomplete historical comparison")
    errors = []
    for i in range(len(rows) // 2, len(rows)):
        # The label of decision i-6 ends at today's close.
        train, today = rows.iloc[:i-5], rows.iloc[i]
        pair = []
        for cols in (BASE, AUG):
            fit = np.column_stack([np.ones(len(train)), train[cols]])
            beta = np.linalg.lstsq(fit, train.realized, rcond=None)[0]
            pair.append(abs(today.realized - np.r_[1., today[cols]] @ beta))
        errors.append(pair)
    errors = pd.DataFrame(errors, columns=["base", "forum"], index=days[-len(errors):])
    mae = errors.mean()
    # Sample contiguous paired forecast errors to retain short-run and horizon dependence.
    length = 10
    rng = np.random.default_rng(20261204)
    starts = rng.integers(0, len(errors)-length+1, size=(5000, (len(errors)+length-1)//length))
    ids = (starts[:, :, None] + np.arange(length)).reshape(len(starts), -1)[:, :len(errors)]
    draws = errors.to_numpy()[ids].mean(axis=1)
    gains = (1 - draws[:, 1] / draws[:, 0]) * 100
    monthly = errors.groupby(errors.index.strftime("%Y-%m")).mean()
    return dict(n=len(errors), first=str(errors.index[0].date()), last=str(errors.index[-1].date()),
                base_mae=mae.base, forum_mae=mae.forum, improvement_pct=100*(1-mae.forum/mae.base),
                block_10_interval_pct=np.quantile(gains, [.025, .975]).tolist(),
                monthly_improvement_pct=(100*(1-monthly.forum/monthly.base)).to_dict())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "capture", "retry", "score", "bridge", "historical"])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    out = args.out.resolve()
    db = out / "source/sentiment.sqlite3"
    if args.action == "capture":
        subprocess.run([sys.executable, "-B", "-m", "sources.sentiment", "--db", str(db), "fetch-91stock"],
                       cwd=HUB, check=True)
    market = load_market(clock())
    if args.action == "freeze":
        model = freeze(out, market)
        result = {k: model[k] for k in ["frozen_at", "rows", "last_label_date"]}
    elif args.action == "historical":
        result = historical(market)
    elif args.action == "score":
        result = score(out, market)
    else:
        model = json.loads((out / "model.json").read_text())
        meta, source = snapshot(db)
        if args.action == "bridge":
            result = {"archive": meta, "retrospective": bridge(model, market, source)}
        else:
            result = dict(capture=capture(out, model, market, meta, source), forward=score(out, market))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
