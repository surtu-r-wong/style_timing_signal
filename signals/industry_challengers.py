"""Four research targets for the nightly report, using only closes through the EW date."""

import numpy as np
import pandas as pd

from backtest.industry_bear_reversals import flip_mask, market_features
from backtest.industry_five_day import fixed_five
from backtest.industry_switch import INDEX, confirmed_regime, industry_signal, select

# Published first-level price series, in the editions used by the five-day study.
CITIC = [f"CI005{i:03d}.WI" for i in range(1, 31)]
SW = [f"801{i:03d}.SI" for i in (
    10, 30, 40, 50, 80, 110, 120, 130, 140, 150, 160, 170, 180, 200, 210, 230,
    710, 720, 730, 740, 750, 760, 770, 780, 790, 880, 890, 950, 960, 970, 980,
)]
EDITIONS = {"citic": ("2020-01-02", CITIC), "sw": ("2021-12-13", SW)}
START = "2014-01-02"


def five_day(incumbent, triggers):
    targets, entries = fixed_five(incumbent, triggers)
    recent = entries.iloc[-5:]
    age = len(recent) - int(recent.argmax()) if recent.any() else 0
    return {"target": int(targets.iloc[-1]), "age": age,
            "start": str(recent.index[-age].date()) if age else None}


def first_gap(prices):
    missing = ~(np.isfinite(prices) & (prices > 0))
    if missing.to_numpy().any():
        bad = missing.any(axis=1) if prices.ndim == 2 else missing
        return str(bad.index[bad][0].date())
    return None


def evaluate(prices, amount, ew):
    """Recompute all entry dates so retries, holidays and missed reports never age a trade."""
    if (not prices.index.equals(ew.index) or not prices.index.equals(amount.index)
            or not ew.index.is_monotonic_increasing or not ew.index.is_unique
            or not ew.isin([-1, 0, 1]).all()):
        raise ValueError("unaligned daily inputs")
    close = prices[INDEX]
    gap = first_gap(close)
    if gap:
        return {"gap": gap}
    bull = confirmed_regime(close)
    relief = market_features(close, amount.where(np.isfinite(amount))).relief
    result = {"bull": int(bull.iloc[-1]), "sessions": [str(t.date()) for t in ew.index[-5:]],
              "relief": None if pd.isna(relief.iloc[-1]) else bool(relief.iloc[-1])}
    for key, (start, codes) in EDITIONS.items():
        panel = prices.loc[start:, codes]
        gap = first_gap(panel)
        if gap:
            result[key] = {"gap": gap}
            continue
        try:
            legs, _ = industry_signal(panel.pct_change(fill_method=None))
            side = legs.industry
            if not side.iloc[-2:].isin([-1, 0, 1]).all() or len(side) < 2:
                raise ValueError("industry score unavailable")
            flips = flip_mask(side) & bull.loc[side.index].eq(0)
            incumbent = ew.loc[side.index]
            item = {"score": float(legs.score.iloc[-1]), "flip": bool(flips.iloc[-1]),
                    "five": five_day(incumbent, flips)}
            if key == "citic":
                item["switch"] = int(select(bull.loc[side.index], incumbent, side).iloc[-1])
                calm = relief.loc[side.index]
                # Unknown relief on a flip must never be treated as a non-trigger.
                unknown = flips & calm.isna()
                if unknown.any() or result["relief"] is None:
                    item["calm"] = {"error": "amount"}
                else:
                    item["calm"] = five_day(incumbent, flips & calm.eq(True))
            result[key] = item
        except (ValueError, TypeError, KeyError, ArithmeticError, IndexError):
            result[key] = {"error": "score"}
    return result


def read_industry(cur, ew_file, day, score):
    """Read the same office snapshot as the other challengers. Never read a future close."""
    cur.execute("SET LOCAL statement_timeout='15s'")
    cur.execute("""SELECT calendar_date, is_business_day FROM data_manager.business_calendar
                   WHERE calendar_id='CN' AND calendar_date BETWEEN %s AND %s ORDER BY 1""",
                (START, day.date()))
    cal = pd.DataFrame(cur.fetchall(), columns=["date", "open"])
    dates = pd.DatetimeIndex(cal.date)
    if cal.open.isna().any() or not dates.equals(pd.date_range(START, day)):
        raise ValueError("incomplete calendar")
    days = dates[cal.open.to_numpy(dtype=bool)]
    values = pd.read_csv(ew_file, usecols=["date", "factor_value"], index_col="date",
                         parse_dates=True).factor_value
    if (not values.index.is_unique or days[-1] != day or values.iloc[-1] != score
            or values.index[-1] != day or not np.isfinite(values.reindex(days)).all()):
        raise ValueError("EW history incomplete or changed")
    cur.execute("""SELECT trade_date, index_code, close::float8,
                          CASE WHEN index_code=%s THEN amount::float8 END
                   FROM stock_selector.index_daily
                   WHERE trade_date BETWEEN %s AND %s AND
                   (index_code=%s OR (trade_date >= %s AND index_code=ANY(%s))
                                  OR (trade_date >= %s AND index_code=ANY(%s)))""",
                (INDEX, START, day.date(), INDEX, *EDITIONS["citic"], *EDITIONS["sw"]))
    quotes = pd.DataFrame(cur.fetchall(), columns=["date", "code", "close", "amount"])
    quotes.date = pd.to_datetime(quotes.date)
    prices = quotes.pivot(index="date", columns="code", values="close")
    prices = prices.reindex(index=days, columns=[INDEX, *CITIC, *SW]).astype(float)
    amount = quotes[quotes.code.eq(INDEX)].set_index("date").amount.reindex(days).astype(float)
    return evaluate(prices, amount, np.sign(values.loc[days]))
