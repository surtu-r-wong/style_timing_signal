"""Dated shadow targets for the evening index-futures report (read-only inputs)."""

import argparse
from contextlib import closing
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from backtest.consensus_revision import aggregate, daily_change, membership, rev20
from backtest.data import _connect, _expiry_from_symbol
from backtest.intraday_flow_pilot import prepare_close_market
from signals.basis_reference import EW_PATH
from signals.common.config import ROOT, load_db_config

REFERENCE = Path("output/reference/futures_challengers")
GROUPS = {"000300.SH": 300, "000852.SH": 1000}


class Missing(ValueError):
    """Safe, operator-facing reason for a missing input."""


def target(direction, reduce_short):
    return -0.5 if direction == -1 and reduce_short else direction


def efficiency_reading(cur, days):
    cur.execute("""SELECT trade_date,symbol,close,oi FROM public.futures_daily
                   WHERE symbol ~ '^IF[0-9]{4}[.]CFE$' AND trade_date BETWEEN %s AND %s""",
                (days[0].date(), days[-1].date()))
    quotes = pd.DataFrame(cur.fetchall(), columns=["date", "symbol", "close", "oi"])
    quotes["date"] = pd.to_datetime(quotes.date)
    if (not quotes.groupby("date").size().reindex(days).eq(4).all()
            or not quotes.close.gt(0).all() or not quotes.oi.ge(0).all()):
        raise Missing("IF 合约行情或持仓量不齐")
    expiry = {}
    for symbol in quotes.symbol.unique():
        nominal = pd.Timestamp(_expiry_from_symbol(symbol))
        ix = days.searchsorted(nominal)
        expiry[symbol] = days[ix] if ix < len(days) else nominal
    tape = prepare_close_market(quotes, days, pd.DataFrame({"IF": 1.}, index=days), expiry)
    move = pd.Series(np.log(tape["old_price"][2:, 0] / tape["new_price"][1:-1, 0]), index=days[2:])
    length = move.abs().rolling(20).sum()
    efficiency = move.rolling(20).sum().abs() / length.where(length > 0)
    value, median = float(efficiency.iloc[-1]), float(efficiency.shift(1).rolling(252).median().iloc[-1])
    if not np.isfinite([value, median]).all():
        raise Missing("IF 路径效率历史不完整")
    return dict(value=value, threshold=median, cut=value >= median)


def scheduled(calendar):
    last = calendar[0]
    due = []
    for day, following in zip(calendar[:-1], calendar[1:]):
        if (day.to_period("W-FRI") != following.to_period("W-FRI")
                or day.month != following.month or (day - last).days > 7):
            due.append(day)
            last = day
    return pd.DatetimeIndex(due)


def deadline(day):
    return day.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=20, minutes=30)


def earnings_score(cur, calendar, due, snapshot):
    # 269 complete breadths feed 250 rolling 20-day means; allow 60 earlier
    # sessions for forecast carry, revision windows and membership warm-up.
    days = calendar[calendar <= snapshot][-329:]
    src = due[(due >= days[0]) & (due <= snapshot)]
    cutoff = deadline(snapshot)
    # The paired collector commits a receipt and the day's investable stock
    # universe in one transaction. An older index roster can contain a stock
    # outside that universe (especially just before month-end reconstitution).
    universe = None
    if snapshot >= pd.Timestamp("2026-10-09"):
        cur.execute("""SELECT params->'codes' FROM stock_selector.backfill_job
                       WHERE mode='consensus_routine' AND status='completed' AND params->>'date'=%s
                       AND updated_at<=%s ORDER BY updated_at DESC LIMIT 1""",
                    (str(snapshot.date()), cutoff))
        receipt = cur.fetchone()
        if not receipt or not receipt[0]:
            raise Missing("应到盈利快照缺当晚完整采集回执")
        universe = set(receipt[0])
    cur.execute("""WITH valid AS (
                       SELECT index_code,effective_date FROM stock_selector.index_constituent
                       WHERE index_code=ANY(%s) AND effective_date<=%s
                       GROUP BY 1,2 HAVING max(updated_at)<=%s
                       AND count(*)=CASE WHEN index_code='000300.SH' THEN 300 ELSE 1000 END),
                   seed AS (SELECT index_code,max(effective_date) AS d FROM valid
                            WHERE effective_date<=%s GROUP BY 1)
                   SELECT m.index_code,m.effective_date,m.ts_code FROM valid v JOIN seed s USING(index_code)
                   JOIN stock_selector.index_constituent m USING(index_code,effective_date)
                   WHERE v.effective_date>=s.d""",
                (list(GROUPS), snapshot.date(), cutoff, days[0].date()))
    members = pd.DataFrame(cur.fetchall(), columns=["index_code", "effective_date", "ts_code"])
    if set(members.index_code) != set(GROUPS) or members.duplicated().any():
        raise Missing("盈利修订缺完整成分名单")
    codes = sorted(members.ts_code.unique())
    cur.execute("""SELECT report_date,ts_code,forecast_horizon,(net_profit*100)::bigint
                   FROM stock_selector.stock_consensus_fy WHERE report_date=ANY(%s)
                   AND ts_code=ANY(%s) AND forecast_horizon IN (1,2) AND updated_at<=%s""",
                (list(src.date), codes, cutoff))
    fy = pd.DataFrame(cur.fetchall(), columns=["date", "code", "horizon", "cents"])
    fy["date"] = pd.to_datetime(fy.date)
    levels = []
    for horizon in (1, 2):
        frame = fy.loc[fy.horizon.eq(horizon)]
        if not src.isin(frame.date).all():
            raise Missing("历史盈利快照缺期")
        raw = frame.pivot(index="date", columns="code", values="cents")
        levels.append(raw.reindex(index=days, columns=codes).astype(float) / 100)
    no_seed = levels[1].iloc[:30].isna().all()
    if no_seed.any():
        cur.execute("""SELECT DISTINCT ON (ts_code) ts_code,(net_profit*100)::bigint
                     FROM stock_selector.stock_consensus_fy WHERE ts_code=ANY(%s)
                     AND report_date=ANY(%s) AND forecast_horizon=2 AND net_profit IS NOT NULL
                     AND updated_at<=%s ORDER BY ts_code,report_date DESC""",
                    (no_seed.index[no_seed].tolist(), list(due[due < days[0]].date), cutoff))
        for code, cents in cur.fetchall():
            levels[1].at[days[0], code] = cents / 100
    revisions = rev20(daily_change(*levels, days))
    breadths = {}
    for code, size in GROUPS.items():
        mask = membership(members, (code,), days)
        if not mask.sum(axis=1).eq(size).all():
            raise Missing("盈利修订历史成分不齐")
        active = set(mask.columns[mask.iloc[-1]])
        if universe is not None:
            active &= universe
        for horizon in (1, 2):
            rows = fy.loc[fy.date.eq(snapshot) & fy.horizon.eq(horizon), "code"]
            if not active.issubset(set(rows)):
                raise Missing("应到盈利快照尚未收齐")
        breadths[code] = aggregate(revisions, mask).breadth
    smooth = pd.DataFrame(breadths).rolling(20).mean().mean(axis=1, skipna=False).tail(250)
    if len(smooth) != 250 or not np.isfinite(smooth).all():
        raise Missing("盈利修订广度历史覆盖不足")
    return float((smooth.iloc[-1] - smooth.mean()) / max(1e-8, smooth.std(ddof=1)))


def earnings_reading(cur, calendar, folder, day):
    due = scheduled(calendar[calendar <= calendar[calendar > day][0]])
    expected = due[-1]
    # Keep the score actually available on its snapshot night, even if the
    # warehouse later revises a previously published constituent or forecast.
    cache = folder / "snapshots"
    for snapshot in reversed(due):
        path = cache / f"{snapshot.date()}.json"
        if path.exists():
            record = json.loads(path.read_text())
            if record["snapshot"] != str(snapshot.date()) or not np.isfinite(record["value"]):
                raise Missing("盈利快照存档无效")
            value = record["value"]
        else:
            if (calendar <= snapshot).sum() < 329:
                break
            cur.execute("""SELECT count(DISTINCT forecast_horizon) FROM stock_selector.stock_consensus_fy
                           WHERE report_date=%s AND forecast_horizon IN (1,2) AND updated_at<=%s""",
                        (snapshot.date(), deadline(snapshot)))
            if cur.fetchone()[0] != 2:
                continue
            try:
                value = earnings_score(cur, calendar, due, snapshot)
            except Missing:
                continue
            write_json(path, dict(snapshot=str(snapshot.date()), value=value))
        return dict(value=value, threshold=0., cut=value > 0, snapshot=str(snapshot.date()),
                    expected=str(expected.date()), delayed=snapshot != expected)
    raise Missing("无可核的已到盈利快照")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(path)


def generate(ew_file, folder, config):
    ew = pd.read_csv(ew_file, usecols=["date", "factor_value"]).iloc[-1]
    day = pd.Timestamp(ew.date)
    score = float(ew.factor_value)
    if not np.isfinite(score):
        raise Missing("标准 EW 无有效分数")
    direction = int(np.sign(score))
    with closing(_connect(config)) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='45s'")
            cur.execute("""SELECT calendar_date FROM data_manager.business_calendar
                           WHERE calendar_id='CN' AND is_business_day AND calendar_date BETWEEN
                           DATE '2019-01-01' AND (%s::date + 21) ORDER BY 1""", (day.date(),))
            calendar = pd.DatetimeIndex([row[0] for row in cur.fetchall()])
            if day not in calendar or not (calendar > day).any():
                raise Missing("交易日历缺信号日或下一交易日")
            result = dict(date=str(day.date()), fill=str(calendar[calendar > day][0].date()),
                          ew_score=score, incumbent=direction)
            for name in ("efficiency", "earnings"):
                cur.execute("SAVEPOINT challenger")
                try:
                    reading = (efficiency_reading(cur, calendar[calendar <= day][-275:])
                               if name == "efficiency" else earnings_reading(cur, calendar, folder, day))
                    result[name] = dict(**reading, target=target(direction, reading["cut"]))
                except Exception as exc:
                    cur.execute("ROLLBACK TO SAVEPOINT challenger")
                    result[name] = dict(error=str(exc) if isinstance(exc, Missing) else type(exc).__name__)
                cur.execute("RELEASE SAVEPOINT challenger")
            # Keep the two existing targets even if an industry input or calculation fails.
            cur.execute("SAVEPOINT industry")
            try:
                from signals.industry_challengers import read_industry
                result["industry"] = read_industry(cur, ew_file, day, score)
            except Exception as exc:
                cur.execute("ROLLBACK TO SAVEPOINT industry")
                result["industry"] = {"error": type(exc).__name__}
            cur.execute("RELEASE SAVEPOINT industry")
    write_json(folder / f"{day.date()}.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ew-file", type=Path, default=ROOT / EW_PATH)
    parser.add_argument("--output", type=Path, default=ROOT / REFERENCE)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    try:
        record = generate(args.ew_file, args.output,
                          load_db_config(args.config) if args.config else load_db_config())
        print(f"股指挑战者 {record['date']}："
              + "，".join(record[k].get("error", "已计算") for k in ("efficiency", "earnings")))
        industry = record["industry"]
        for key, label in (("citic", "中信一级"), ("sw", "申万一级")):
            item = industry.get(key, industry)
            reason = item.get("error") or item.get("gap") or item.get("calm", {}).get("error")
            print(label + (" 缺报或部分缺报 " + reason if reason else " 已计算"))
        return 0
    except Exception as exc:
        print("股指挑战者输入暂缺：" + (str(exc) if isinstance(exc, Missing) else type(exc).__name__))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
