import numpy as np
import pandas as pd

from backtest.industry_cycle import market_forward, monthly_baskets, spot_account
from backtest.industry_hierarchy_cycle import available_scores, baskets
from backtest.industry_hierarchy_inputs import mean_by_snapshot


def test_month_end_selection_is_lagged_and_stable_can_overlap():
    dates = pd.bdate_range("2023-01-23", "2023-03-06")
    i = np.arange(len(dates))
    daily = pd.DataFrame({"winner": .01, "loser": np.where(i % 2, -.04, .015),
                          "noisy": np.where(i % 2, -.02, .02)}, index=dates)
    daily.loc["2023-02-01", ["winner", "loser"]] = [-.12, .20]
    prices = (1+daily).cumprod()
    legs, picks = monthly_baskets(prices, 5, 1)
    assert picks[0]["ranked_on"] == pd.Timestamp("2023-01-31")
    assert picks[0]["top"] == picks[0]["stable"] == "winner"
    assert picks[0]["bottom"] == "loser"
    np.testing.assert_allclose(legs.loc["2023-02-01"], [-.12, -.12, .2])
    shorter, _ = monthly_baskets(prices.loc[:"2023-02-09"], 5, 1)
    pd.testing.assert_frame_equal(shorter, legs.loc[shorter.index])
    blank, picks = monthly_baskets(prices, 5, 2)
    assert blank.empty and not picks


def test_spot_accounts_charge_at_next_close_and_earn_after_fill():
    day = pd.bdate_range("2023-01-02", periods=6)
    market = pd.Series([0., .4, .02, -.01, .30, .05], index=day)
    sides = pd.DataFrame({"side": [1, 1, 0, 0, 0, 0]}, index=day)
    net, turn = spot_account(sides, market)
    np.testing.assert_allclose(net.side, [0, -.0003, .02, -.0103, 0, 0])
    np.testing.assert_allclose(turn.side, [0, 1, 0, 1, 0, 0])
    np.testing.assert_allclose(market_forward(market, 2).iloc[0], 1.02*.99-1)
    assert market_forward(market, 2).tail(3).isna().all()


def test_hierarchy_missing_held_quote_keeps_roster_and_restarts_signal_warmup():
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2019-01-02", periods=490)
    rets = pd.DataFrame(rng.normal(0, .012, (len(dates), 6)), index=dates, columns=list("abcdef"))
    clean, roster = baskets(rets, 12, [2])
    pick = next(r for r in roster if r["first_return"] >= dates[225])
    gap = pick["first_return"]
    rets.loc[gap, pick["top"].split("|")[0]] = np.nan
    actual, new_roster = baskets(rets, 12, [2])
    assert next(r for r in new_roster if r["first_return"] == gap) == pick
    assert np.isnan(actual[2].at[gap, "top"])
    assert np.isfinite(clean[2].at[gap, "top"])
    score = available_scores(actual[2], "stable")["spot"]
    i = dates.get_loc(gap)
    assert dates[i-1] in score.index and not score.index.intersection(dates[i:i+139]).size
    assert dates[i+139] in score.index


def test_published_member_snapshot_takes_effect_after_known_close_and_replaces_list():
    dates = pd.bdate_range("2025-01-06", periods=5)
    r = pd.DataFrame({"a":[.1]*5,"b":[.02]*5},index=dates)
    snapshots = pd.DataFrame({"usable":[dates[0],dates[0],dates[2]],
                              "stock_code":["a","b","b"],"l1":["X","X","X"]})
    panels, _ = mean_by_snapshot(snapshots, r, ["l1"], dates[-1], "test", "v1")
    assert panels["l1"].index.equals(dates[1:])
    np.testing.assert_allclose(panels["l1"].X, [.06,.06,.02,.02])
