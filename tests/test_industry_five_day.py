import numpy as np
import pandas as pd
import pytest

from backtest.industry_five_day import (
    ALL, BASELINE, CITIC, breadth_stats, event_summary, fixed_five, interval_clusters,
    periods, reconcile,
)
from backtest.intraday_flow_pilot import batch_close_ledgers, prepare_close_market


def test_five_targets_ignore_early_retriggers_and_rejoin_live_ew():
    ew = pd.Series([-1, -1, 1, -1, -1, -1, 1, -1, -1, 1, -1])
    flags = pd.Series([False, True, False, False, False, True, False, False, True, False, False])
    targets, entries = fixed_five(ew, flags)
    assert targets.tolist() == [-1, 1, 1, 1, 1, 1, 1, -1, 1, 1, 1]
    assert np.flatnonzero(entries).tolist() == [1, 8]
    for n in range(1, len(ew)+1):
        part, taken = fixed_five(ew[:n], flags[:n])
        pd.testing.assert_series_equal(part, targets[:n])
        pd.testing.assert_series_equal(taken, entries[:n])
    with pytest.raises(ValueError):
        fixed_five(ew, flags.shift())


def test_t_plus_five_can_start_second_block_and_reconcile_to_full_account():
    dates = pd.bdate_range("2024-01-02", periods=28)
    ew = pd.Series(-1., index=dates)
    trigger = pd.Series(False, index=dates)
    trigger.iloc[[2, 7, 19]] = True
    key = CITIC, ALL
    targets = pd.DataFrame({BASELINE: ew})
    targets[key], entries = fixed_five(ew, trigger)
    px = pd.DataFrame({"date": dates, "symbol": "IC1", "oi": 1.,
                       "close": 100 * np.cumprod(1. + np.sin(np.arange(len(dates))) / 40)})
    market = prepare_close_market(px, dates, pd.DataFrame({"IC": 1.}, index=dates), {})
    books = batch_close_ledgers(market, targets)
    assert books[key].decision_signal.iloc[2] == -1
    assert books[key].decision_signal.iloc[3:13].eq(1).all()
    assert books[key].decision_signal.iloc[13] == -1
    rows = reconcile(books, {key: entries}, targets)
    assert rows.triggers.tolist() == [2, 1]
    assert rows.restore.tolist() == [dates[13], dates[25]]
    assert rows.ratio.prod() == pytest.approx(books[key].equity.iloc[-1]/books[BASELINE].equity.iloc[-1])


def test_month_sensitivity_excludes_only_two_months():
    dates = pd.bdate_range("2023-12-28","2026-12-08")
    selected = periods(dates)["去两个已知月"]
    assert len(selected) < len(dates)
    assert list(selected) == [t for t in dates if (t.year, t.month) not in {(2024,2), (2026,11)}]
    assert pd.Timestamp("2026-02-10") in selected


def test_overlapping_endpoints_and_chained_clusters():
    assert interval_clusters([1, 1, 5, 9, 14]).tolist() == [1, 1, 1, 1, 2]
    with pytest.raises(ValueError):
        interval_clusters([5, 1])


def test_sw_first_representative_and_exclusion_of_chained_citic_interval():
    dates = pd.bdate_range("2024-02-01", periods=16)
    events = pd.DataFrame({"family": [CITIC, "申万一级", "申万二级", "申万三级", "申万一级"],
                           "position": [0, 3, 7, 12, 12], "spot5": [.01, -.01, .02, .04, .05]})
    events["date"] = dates[events.position]
    events["episode"], events["ew"] = dates[0], -1
    events["spot10"] = events["after5"] = events["excess"] = .01
    events["relief"] = events["persistent"] = events["common"] = True
    summary, groups = event_summary(events)
    assert groups.with_citic.tolist() == [True, True, True, False, False]
    assert summary.iloc[-2].n == 2
    assert summary.iloc[-1].n == 1 and summary.iloc[-1].spot5_mean == .05


def test_breadth_is_based_on_four_day_net_sector_contribution():
    values = pd.DataFrame([[.03, -.01, -.01, .01], [-.02, .03, 0, -.02]])
    result = breadth_stats(values)
    assert result["positive"] == 2
    assert not result["majority"]
    assert result["fraction"] == .5
    assert result["largest"] == pytest.approx(2/3)
    assert np.isnan(breadth_stats(-values.abs())["largest"])
