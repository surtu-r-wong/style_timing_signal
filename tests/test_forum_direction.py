import numpy as np
import pandas as pd

from backtest.forum_direction import ledger, result, signals


def test_extreme_thresholds_use_prior_scores_and_position_persists():
    score = pd.Series([*range(1, 61), 0, 35, 90, np.nan])
    s = signals(score)
    assert s.contrarian.iloc[:60].isna().all()
    assert np.isclose(s.low.iloc[60], np.quantile(range(1, 61), .2))
    assert s.contrarian.iloc[60:].tolist() == [1., 1., 0., 0.]
    assert s.momentum.iloc[59] == 1
    assert s.momentum.iloc[-1] == s.momentum.iloc[-2]


def test_evening_signal_gets_only_return_after_next_session_close():
    days = pd.to_datetime(["2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"])
    panel = pd.DataFrame({"a": 50., "b": 50., "c": 50.}, index=days)
    prices = pd.DataFrame({"500": [100, 200, 180, 90], "1000": [100, 200, 200, 100]}, index=days)
    d = ledger(panel, prices.astype(str), days[2])
    assert (d.fill.iloc[0], d.end.iloc[0]) == (days[1], days[2])
    assert np.isclose(d.market_return.iloc[0], -.05)
    assert d.market_return.iloc[1:].isna().all()


def test_constant_exposure_has_no_timing_edge_and_pays_both_transaction_costs():
    d = pd.DataFrame({"contrarian": [1., 1.], "market_return": [0., 0.]})
    stat = result(d, "contrarian", 10)
    assert stat["edge_pp"] == 0 and stat["round_trips"] == 1
    assert np.isclose(stat["net_pct"], 100*(.999**2 - 1))
