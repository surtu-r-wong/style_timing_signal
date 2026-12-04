import numpy as np
import pandas as pd

from backtest import forum_volatility as study
from backtest.forum_volatility import eligible, market_frame, window


def test_five_returns_begin_after_next_close_and_a_missing_leg_keeps_its_slot():
    days = pd.bdate_range("2026-11-20", periods=10)
    prices = pd.DataFrame({"500": [100, 180, 181, 184, 182, 178, 185, 192, 191, 196],
                           "1000": [100, 180, 172, 176, 173, 168, 174, 177, 179, 180]},
                          index=days)
    result = market_frame(prices, days)
    expected = prices.pct_change().iloc[2:7].mean(axis=1).std()
    assert np.isclose(result.loc[days[0], "realized"], expected)
    assert window(days, days[0]) == (days[1], days[6])
    prices.iloc[3, 1] = np.nan
    assert np.isnan(market_frame(prices, days).loc[days[0], "realized"])


def test_only_on_time_publication_receipt_and_prediction_count():
    day = pd.Timestamp("2026-12-03")
    fill = pd.Timestamp("2026-12-04")
    local = lambda text: pd.Timestamp(text, tz="Asia/Shanghai")
    pub = local("2026-12-03 18:10")
    received = local("2026-12-04 09:53")
    assert eligible(day, fill, pub, received, local("2026-12-04 10:00"))
    assert not eligible(day, fill, pub, received, local("2026-12-04 15:00"))
    assert not eligible(day, fill, pub, local("2026-12-04 15:10"), local("2026-12-04 15:11"))
    assert not eligible(day, fill, pub, local("2026-12-03 17:00"), received)


def test_first_forecast_survives_revision_and_is_scored_only_with_a_complete_window(tmp_path, monkeypatch):
    days = pd.bdate_range("2026-12-03", periods=8)
    mkt = pd.DataFrame({"abs_return": .01, "vol5": .013, "vol20": .014, "realized": .02}, index=days)
    source = pd.DataFrame([[100, 21, 61, 4., 35.]], columns=[*study.SCOPES, "sample", "price"], index=days[:1])
    meta = dict(last_day="2026-12-03", published="2026-12-03T18:10:00+08:00",
                arrived="2026-12-04T09:53:00+08:00", sha256="initial")
    model = study.save_first(tmp_path / "model.json", {"coefficients": {"base": [.01, 0, 0, 0, 0],
                                                                        "forum": [.019, 0, 0, 0, 0, 0]}})
    monkeypatch.setattr(study, "clock", lambda: pd.Timestamp("2026-12-04 10:00", tz=study.TZ))
    assert study.capture(tmp_path, model, mkt, meta, source)["status"] == "recorded"
    pred = tmp_path / "predictions/2026-12-03.json"
    first = pred.read_bytes()
    assert study.capture(tmp_path, model, mkt, dict(meta, sha256="revision"), source)["status"] == "already_recorded"
    assert pred.read_bytes() == first
    assert study.score(tmp_path, mkt)["pending"] == 1
    monkeypatch.setattr(study, "clock", lambda: pd.Timestamp("2026-12-11 18:00", tz=study.TZ))
    assert study.score(tmp_path, mkt.assign(realized=np.nan))["scored"] == 0
    assert np.isclose(study.score(tmp_path, mkt)["mae_improvement_pct"], 90)
    assert np.isclose(study.score(tmp_path, mkt.assign(realized=.01))["forum_mae"], .001)
