import json

import numpy as np
import pandas as pd
import pytest

from backtest.industry_bear_reversals import (
    attribution, disagreement, flip_mask, market_features, participation, realized_windows,
)
from backtest.industry_switch import confirmed_regime, industry_signal, select
from backtest import industry_switch_forward as forward


def test_confirmed_reversal_no_backdating_and_inclusive_thresholds():
    px = pd.Series([100., 105., 120., 130., 104., 100., 119., 120.])
    expected = [np.nan, np.nan, 1, 1, 0, 0, 0, 1]
    for n in range(1, len(px) + 1):
        np.testing.assert_allclose(confirmed_regime(px[:n]), expected[:n], equal_nan=True)
    with pytest.raises(ValueError):
        confirmed_regime(pd.Series([1., np.nan, 2.]))


def test_fallback_and_flip_never_jump_a_missing_day():
    state = pd.Series([0, 0, 0, 1, 0, np.nan])
    ew = pd.Series([-1] * 6)
    industry = pd.Series([-1, np.nan, 1, -1, 1, 1])
    assert select(state, ew, industry).tolist() == [-1, -1, 1, -1, 1, -1]
    assert flip_mask(industry).tolist() == [False, False, False, False, True, False]
    with pytest.raises(ValueError):
        select(state, ew, industry.iloc[1:])


def test_same_month_selection_and_burn_in_survive_future_truncation():
    dates = pd.bdate_range("2020-01-01", periods=510)
    rng = np.random.default_rng(7)
    panel = pd.DataFrame(rng.normal(0, .01, (510, 20)), index=dates,
                         columns=[f"i{i}" for i in range(20)])
    full, rosters = industry_signal(panel)
    short, _ = industry_signal(panel.iloc[:-10])
    pd.testing.assert_frame_equal(short, full.iloc[:-10])
    first = min(row["first_return"] for row in rosters.values())
    assert full.score.first_valid_index() == dates[dates.get_loc(first) + 138]
    panel.iloc[-5, :] = np.nan
    latest, _ = industry_signal(panel)
    assert latest.industry.tail(5).isna().all()


def test_stress_threshold_excludes_recent_days_and_missing_means_unknown():
    px = pd.Series(100 * 1.01 ** np.arange(80))
    amount = pd.Series([100.] * 80)
    amount.iloc[-2:] = [1., 200.]
    out = market_features(px, amount)
    assert out.relief.iloc[-1] and out.prior_peak_ratio.iloc[-1] > 90
    amount.iloc[-3] = 0
    assert pd.isna(market_features(px, amount).relief.iloc[-1])
    panel = pd.DataFrame({"a": [-.1]*5 + [.1]*5, "b": [-.1]*10, "c": [np.nan]*5 + [.1]*5})
    result = participation(panel).iloc[-1]
    assert result.expanding and result.industry_up_5 == .5 and result.previous_up_5 == 0


def test_fill_cost_included_and_final_rebalance_excluded():
    # Day 1: old position gains 10%, 1% of prior equity is charged at entry.
    # Day 2: new position gains 20%, exit rebalance charge must be excluded.
    net = pd.Series([0, .09, .18, .04, .01])
    cost = pd.Series([0, .01, .02, 0, 0])
    one = realized_windows(net, cost, 1)
    two = realized_windows(net, cost, 2)
    assert one.iloc[0] == pytest.approx(1.09 / 1.10 * 1.20 - 1)
    # For a two-day hold the day-2 rebalance is inside the window and is charged.
    assert two.iloc[0] == pytest.approx(1.09 / 1.10 * 1.18 * 1.04 - 1)
    assert two.tail(3).isna().all()
    d = pd.DataFrame(dict(lead=[True, True, False, False, False], switch_net=net,
                          switch_cost=cost, ew_net=0., ew_cost=0.))
    row = disagreement(d, 0)
    assert row["lead_closed"] and row["lead_days"] == 2
    assert row["lead_gap"] == pytest.approx(two.iloc[0])
    incomplete = disagreement(d.iloc[:3], 0)
    assert not incomplete["lead_closed"] and incomplete["lead_days"] == 1
    assert incomplete["lead_gap"] == pytest.approx(one.iloc[0])
    d["switch"], d["ew"], d["flip"], d["known"] = [1, 1, -1, -1, -1], -1, False, False
    result = attribution(d)
    assert result.days.tolist() == [2, 1]
    assert result.log_gap.sum() == pytest.approx(np.log(1.09/1.10*1.18*1.04*1.01))


def test_first_write_wins_deadline_and_tamper_detection(tmp_path):
    day, fill = "2026-12-11", "2026-12-14"
    assert forward.timely(day, fill, forward.close_time(day))
    assert not forward.timely(day, fill, forward.close_time(day) - pd.Timedelta("1s"))
    assert not forward.timely(day, fill, forward.close_time(fill))
    path = tmp_path / "records" / (day + ".json")
    row = dict(day=day, fill=fill, protocol="demo", previous=None, recorded_at=forward.close_time(day).isoformat())
    assert forward.put_once(path, {**row, "sha256": forward.digest(row)})
    assert not forward.put_once(path, {"other": 1})
    assert forward.read_records(tmp_path, "demo") == [row]
    tampered = json.loads(path.read_text())
    tampered["fill"] = "2026-12-15"
    path.write_text(json.dumps(tampered))
    with pytest.raises(ValueError):
        forward.read_records(tmp_path, "demo")


def test_prospective_score_marks_only_after_fill_and_splits_gaps():
    days = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]
    def row(i, price):
        quotes = [dict(symbol=x+"2703.CFE", close=price, oi=10) for x in ("IC", "IM")]
        return dict(day=days[i], fill=days[i+1], contracts=quotes, switch=1, ew=-1,
                    bull=0, industry=1, score=.1, industry_flip=False, four_wins=False)
    rows = [row(0, 90), row(1, 100), row(2, 110), row(4, 130)]
    summary = forward.score(rows)
    first, second = summary["segments"]
    assert summary["interruptions"] == 1
    assert first["fills"] == 2 and first["marked_days"] == 1
    assert first["switch"]["nav"] > 1.099 and first["ew"]["nav"] < .90
    assert first["mean_daily_gap"] > .09
    assert second["fills"] == 0 and "ew" not in second
    assert forward.score(rows[:2])["segments"][0]["switch"]["nav"] == pytest.approx(.9997)


def test_capture_replay_is_idempotent_and_rejects_bridge_revisions(tmp_path, monkeypatch):
    px = pd.DataFrame({"A": [1., 2.]}, index=pd.to_datetime(["2026-12-08", "2026-12-09"]))
    ew = tmp_path / "ew.csv"
    ew.write_text("date,position\n2026-12-09,1\n2026-12-10,1\n")
    monkeypatch.setattr(forward, "EW", ew)
    monkeypatch.setattr(forward, "read_snapshot",
                        lambda now, codes: (px, px.index[-1]+pd.Timedelta("1d"), []))
    monkeypatch.setattr(forward, "decision", lambda px, *args: {"day": str(px.index[-1].date())})
    monkeypatch.setattr(forward, "timely", lambda *args: True)
    forward.capture(tmp_path, "test")
    forward.capture(tmp_path, "test")
    assert len(forward.read_records(tmp_path, "test")) == 1
    px.loc[pd.Timestamp("2026-12-10")] = 3.
    px.iloc[0, 0] = 5.
    with pytest.raises(ValueError, match="revision"):
        forward.capture(tmp_path, "test")
    px.iloc[0, 0] = 1.
    forward.capture(tmp_path, "test")
    rows = forward.read_records(tmp_path, "test")
    assert list(rows[-1]["closes"]) == ["2026-12-10"]
