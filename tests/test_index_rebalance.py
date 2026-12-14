import numpy as np
import pandas as pd
import pytest

from backtest.index_rebalance import (
    cash_loss,
    drift,
    estimate,
    event_dates,
    portfolios,
    sector_allocation,
    interim_changes,
)
from backtest.index_rebalance_study import distance, futures_exposure


def test_review_uses_next_trading_day_after_second_friday():
    cal = pd.bdate_range("2021-06-01", "2021-12-31").difference(
        pd.to_datetime(["2021-06-14"])
    )
    dates = event_dates(cal)
    assert list(dates) == list(pd.to_datetime(["2021-06-15", "2021-12-13"]))
    assert distance(cal, dates).loc["2021-06-11":"2021-06-16"].tolist() == [-1, 0, 1]


def test_swap_uses_pre_weights_for_survivors_and_reverse_drifts_incoming():
    before = np.array([0.2, 0.4, 0.4, 0])
    after = np.array([0.0, 0.2, 0.4, 0.4])
    old, reset, swap, funded = portfolios(
        before, after, [1.0, 2.0, 1.0, 1.0], [1.0, 1.0, 1.0, 2.0]
    )
    np.testing.assert_allclose(old, np.array([1, 4, 2, 0]) / 7)
    np.testing.assert_allclose(reset, [0, 0.25, 0.5, 0.25])
    np.testing.assert_allclose(swap, [0, 0.5, 0.25, 0.25])
    np.testing.assert_allclose(funded, np.array([0, 4, 2, 1]) / 7)
    with pytest.raises(ValueError):
        portfolios(before, after, [1.0, np.nan, 1.0, 1.0], np.ones(4))


def test_no_change_has_no_composition_effect_even_with_reweighting():
    t = pd.date_range("2024-01-01", periods=4)
    x = pd.DataFrame([[0.1, 0.2], [0.05, -0.1], [np.nan, 0.1], [0.02, 0.0]], index=t)
    _, r = estimate(x, t[1], 1, np.array([0.5, 0.5]), np.array([0.3, 0.7]))
    np.testing.assert_allclose(r["impact"], 0.0, atol=1e-14)
    assert r["all_weights"][0] != 0
    nav = (1 + x.fillna(0)).cumprod().mean(axis=1)
    np.testing.assert_allclose(r["old"], nav.pct_change().dropna())


def test_daily_sector_allocation_separates_between_and_within():
    x = np.array([[0.1, 0.2, -0.2], [0.2, 0.1, 0.05]])
    before, after = np.array([0.5, 0.5, 0]), np.array([0, 0.5, 0.5])
    r = drift(np.cumprod(1 + x, axis=0), [before, after])
    separate = sector_allocation(x, ["a", "b", "c"], before, after)
    np.testing.assert_allclose(separate, r[:, 1] - r[:, 0])
    np.testing.assert_allclose(
        sector_allocation(x, ["a"] * 3, before, after), 0, atol=1e-14
    )


def test_ex_dividend_adjustment_never_deducts_a_split_as_cash():
    x = pd.DataFrame(
        {
            "prev": [10.0] * 4,
            "ref": [9.8, 5.0, 4.9, 10.1],
            "cash": [None, None, 0.2, None],
        }
    )
    np.testing.assert_allclose(cash_loss(x), [0.02, 0.0, 0.02, 0.0])


def test_exposure_uses_previous_fill_cost_and_two_day_signal_lag():
    position = pd.Series([-1, 1, 0, 0])
    net = pd.Series([0.0, -0.0003, 0.0194, 0.01])
    cost = pd.Series([0.0, 0.0003, 0.0006, 0.0])
    np.testing.assert_allclose(
        futures_exposure(position, net, cost), [0.0, 0.0, -1 / 0.9997, 1.02 / 1.0194]
    )


def test_interim_changes_begin_strictly_after_snapshot_and_do_not_reweight_survivors():
    dates = pd.bdate_range("2025-01-01", periods=6)
    daily = pd.DataFrame(0.0, index=dates, columns=list("abcd"))
    daily.loc[dates[2] :, "c"] = 0.10
    daily.loc[dates[5], "d"] = -0.10
    snapshots = pd.DataFrame(
        {
            "date": dates[[2, 2, 3, 3, 4, 4]],
            "code": list("acacad"),
            "w": [0.8, 0.2, 0.1, 0.9, 0.7, 0.3],
        }
    )
    impact, records = interim_changes(
        daily, dates[0], np.array([0.5, 0.5, 0.0, 0.0]), snapshots
    )
    assert len(records) == 2
    np.testing.assert_allclose(
        impact, [0.0, 0.0, 0.0, 0.02, 0.022 / 1.02, -0.03], atol=1e-14
    )
