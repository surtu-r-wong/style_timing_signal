import numpy as np
import pandas as pd
import pytest

from backtest.execution_ledger import contract_ledger
from backtest.industry_relief_path import (
    cash_roundtrips, match_relief, replay, sector_day, separated,
)
from backtest.industry_switch import leg_scores
from backtest.intraday_flow_pilot import prepare_close_market


@pytest.mark.parametrize("horizon", [5, 10])
def test_staggered_roundtrips_equal_independent_trades_with_roll_and_costs(horizon):
    dates = pd.bdate_range("2021-01-01", periods=26)
    quotes = pd.DataFrame([dict(date=dt, symbol=sym, close=100 + k * 4 + np.sin(i),
                                oi=100 if (i // 3) % 2 == k else 20)
                           for i, dt in enumerate(dates) for k, sym in enumerate(["IC1", "IC2"])])
    weights = pd.DataFrame({"IC": 1.}, index=dates)
    market = prepare_close_market(quotes, dates, weights, {})
    result = cash_roundtrips(market, horizon)
    for i in range(len(dates)-horizon-1):
        part = dates[i:i+horizon+2]
        targets = pd.Series([1.] * horizon + [0., 0.], index=part)
        book = contract_ledger(quotes[quotes.date.isin(part)], targets, weights.loc[part], cost_bps=3.)
        assert result.iloc[i] == pytest.approx(book.equity.iloc[-1] - 1, abs=1e-12)
        assert book.turnover.iloc[-1] > 0
    assert result.tail(horizon + 1).isna().all()


def test_relief_isolation_counts_only_new_spells():
    flags = pd.Series([True, True, False, True, False, True, True, False, True, False, True])
    assert np.flatnonzero(separated(flags)).tolist() == [0, 8]


def test_matching_requires_same_episode_and_disjoint_windows():
    dates = pd.bdate_range("2020-01-01", periods=16)
    d = pd.DataFrame(dict(bear=True, relief=True, flip=False, market20=-.10, spot5=.05,
                          episode=1, net5=.01), index=dates)
    d.loc[dates[7], "flip"] = True
    d.loc[dates[:2], "episode"] = 0
    d.loc[dates[12:], "market20"] = -.13
    d.loc[dates[2], "market20"] = -.12
    chosen = match_relief(d).iloc[0]
    assert chosen.peer_date == dates[2]
    d.loc[dates[2], "spot5"] = -1.
    assert match_relief(d).iloc[0].peer_date == dates[2]
    d.loc[dates[2], "relief"] = False
    assert match_relief(d).iloc[0].peer_date == dates[12]
    d.loc[dates[12:], "relief"] = False
    assert match_relief(d).iloc[0].candidates == 0


def test_centered_attribution_cancels_overlap_and_market_move():
    series = pd.Series(np.arange(18) / 100, index=[f"s{i}" for i in range(18)])
    top, low = list(series.index[7:15]), list(series.index[:8])
    rows = sector_day("2024-02-01", series, top, low)
    shifted = sector_day("2024-02-01", series + .21, top, low)
    np.testing.assert_allclose(rows.bp, shifted.bp, atol=1e-12)
    assert rows.set_index("code").at["s7", "bp"] == 0
    assert rows.bp.sum() == pytest.approx(700.)
    with pytest.raises(ValueError):
        sector_day("2024-02-01", series.dropna().mask(series.index == "s7"), top, low)


def test_subtracting_contribution_matches_direct_low_leg_replacement():
    dates = pd.bdate_range("2020-01-01", periods=160)
    panel = pd.DataFrame(np.random.default_rng(123).normal(0, .02, (160, 20)), index=dates)
    actual = pd.DataFrame({"top": panel.iloc[:, :8].mean(axis=1),
                           "stable": panel.iloc[:, 8:16].mean(axis=1)})
    delta = (panel.mean(axis=1) - panel[8]).tail(4) * 1e4 / 8
    score, flip = replay(actual.tail(65), delta)
    panel.loc[dates[-4:], 8] = panel.mean(axis=1).tail(4)
    alternate = actual.copy()
    alternate["stable"] = panel.iloc[:, 8:16].mean(axis=1)
    direct = leg_scores(alternate).factor_value.round(4)
    assert score == direct.iloc[-1]
    assert flip == (direct.iloc[-1] > 0 and direct.iloc[-2] < 0)
