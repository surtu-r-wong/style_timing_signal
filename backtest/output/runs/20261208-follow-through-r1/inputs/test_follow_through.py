import numpy as np
import pandas as pd

from backtest.follow_through import (
    PILOT, breadth_series, cluster_holdout, episodes, event_rows, summaries,
)


def sample():
    dates = pd.bdate_range("2022-01-03", periods=100)
    closes = [100.] * 60 + [88, 89, 87, 87.5, 88, 88.5, 90, 91] + [91.] * 32
    bars = pd.DataFrame({"close": closes, "open": closes, "volume": 100}, index=dates)
    bars["high"] = bars.close + 1
    bars["low"] = bars.close - 1
    bars.loc[dates[66], "volume"] = 110
    b = pd.DataFrame(dict(advance_ema10=.6, low_share=.1, above200_share=.4, zweig=False), index=dates)
    b.loc[dates[63], "low_share"] = .2
    return bars, b


def test_reset_requires_a_new_day_and_entry_starts_after_confirmation():
    bars, b = sample()
    episode, = episodes(bars)
    # Price at day 62 equals the first origin's low: equality preserves the attempt.
    assert episode["day4"] == (63, 60)
    bars.loc[bars.index[62], ["close", "open", "low"]] = [86.9, 86.9, 86.]
    episode, = episodes(bars)
    assert episode["day4"] == episode["ftd"] == (66, 63)
    day4, ftd = event_rows("test", bars, b)
    assert day4["breadth"] == ftd["breadth"] == "pass"
    assert ftd["entry_day"] == bars.index[67] and ftd["end20"] == bars.index[86]
    assert ftd["ret20"] == 0 and not ftd["failed20"]
    changed = bars.copy()
    changed.loc[bars.index[70], ["open", "close", "low"]] = [87, 87, 80]
    changed_ftd = event_rows("test", changed, b)[1]
    assert changed_ftd["signal"] == ftd["signal"]
    assert changed_ftd["failed20"] and changed_ftd["mae20"] == 80/91-1
    assert event_rows("test", bars.iloc[:70], b)[1]["status"] == "pending"
    changed.loc[bars.index[75], "volume"] = np.nan
    assert event_rows("test", changed, b)[1]["status"] == "data_gap"


def test_breadth_excludes_flats_and_restarts_after_partial_coverage():
    dates = pd.bdate_range("2022-01-03", periods=75)
    counts = pd.DataFrame(dict(active=1000, adjusted=1000, advances=450, declines=300, flat=250,
                               eligible20=900, lows20=90, eligible200=800, above200=200), index=dates)
    counts.loc[dates[50]] //= 5
    breadth = breadth_series(counts, dates)
    assert breadth.advance_ema10.iloc[49] == .6
    assert np.isnan(breadth.low_share.iloc[50])
    assert breadth.advance_ema10.iloc[50:60].isna().all()
    assert breadth.advance_ema10.iloc[60] == .6
    assert breadth.low_share.iloc[60] == .1 and breadth.above200_share.iloc[60] == .25


def test_a_later_breadth_improvement_cannot_rescue_the_first_confirmation():
    bars, b = sample()
    bars.loc[bars.index[67], "volume"] = 150
    b.loc[bars.index[67], "low_share"] = .01
    ftd = event_rows("300", bars, b)[1]
    assert ftd["signal"] == bars.index[66] and ftd["breadth"] == "reject"


def test_wind_pilot_and_unknown_breadth():
    bars = pd.read_csv(PILOT, skiprows=5, parse_dates=["Date"]).set_index("Date").drop(columns="amt")
    b = pd.DataFrame(np.nan, index=bars.index, columns=["advance_ema10", "low_share", "above200_share", "zweig"])
    events = pd.DataFrame(event_rows("300", bars, b))
    s = summaries(events).set_index("arm")
    assert tuple(s.loc["day4", ["mature", "positive"]]) == (9, 5)
    assert tuple(s.loc["ftd", ["mature", "positive", "failed"]]) == (9, 4, 5)
    assert s.at["ftd_unknown", "mature"] == 9 and s.at["ftd_reject", "mature"] == 0


def test_cluster_counts_overlapping_market_windows_once():
    dates = pd.bdate_range("2022-01-03", periods=65)
    rows = [dict(arm="ftd", period="holdout", status="mature", entry_day=dates[i], end20=dates[i+19])
            for i in (0, 10, 23, 43)]
    assert cluster_holdout(pd.DataFrame(rows)).market_window.tolist() == [1, 1, 1, 2]
