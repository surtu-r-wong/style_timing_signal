from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from deploy.daily_signals.check_challenger_delivery import check_message
from deploy.daily_signals.industry_report import LABELS, industry_lines
from deploy.daily_signals.notify_wechat import challenger_lines
from signals import industry_challengers as ic
from signals.futures_challengers import REFERENCE, write_json

DAY, FILL = date(2026, 12, 14), date(2026, 12, 15)
SESSIONS = pd.bdate_range(end=DAY, periods=8)


@pytest.fixture
def inputs(monkeypatch):
    prices = pd.DataFrame(100., index=SESSIONS, columns=[ic.INDEX, *ic.CITIC, *ic.SW])
    prices.loc[SESSIONS[1]:, ic.INDEX] = 79.
    amount = pd.Series(1., index=SESSIONS)
    ew = pd.Series(-1, index=SESSIONS)

    def signal(returns):
        side = ([-1, -1, -1, 1, -1, 1, -1, 1] if len(returns.columns) == 30
                else [-1, -1, -1, -1, -1, 1, 1, 1])
        s = pd.Series(side[:len(returns)], index=returns.index)
        return pd.DataFrame({"score": s * .34, "industry": s}), {}

    def features(close, current):
        flags = pd.Series(close.index == SESSIONS[5], index=close.index)
        return pd.DataFrame({"relief": flags.where(current.notna())})

    monkeypatch.setattr(ic, "industry_signal", signal)
    monkeypatch.setattr(ic, "market_features", features)
    return prices, amount, ew


def test_no_extension_and_independent_relief_entry(inputs):
    obs = ic.evaluate(*inputs)
    assert obs["bull"] == 0 and obs["citic"]["switch"] == 1
    assert obs["citic"]["five"] == {"age": 5, "target": 1, "start": "2026-12-08"}
    assert obs["citic"]["calm"] == obs["sw"]["five"] == {
        "age": 3, "target": 1, "start": "2026-12-10"}
    lines = industry_lines(obs, str(DAY), -1)
    assert "第 5/5 日" in lines[2] and "第 3/5 日" in lines[3]
    assert all(s.endswith("目标 满多｜分歧") for s in lines[1:])


def test_switch_follows_ew_in_bull_and_five_days_can_finish_in_bull(inputs):
    px, amount, ew = inputs
    px.loc[SESSIONS[-1], ic.INDEX] = 101.
    obs = ic.evaluate(px, amount, ew)
    assert obs["bull"] == 1 and not obs["citic"]["flip"]
    assert obs["citic"]["switch"] == -1
    assert obs["citic"]["five"]["target"] == 1
    assert "满空｜一致" in industry_lines(obs, str(DAY), -1)[1]


def test_missing_sw_close_never_forward_fills_or_blocks_citic(inputs):
    px, amount, ew = inputs
    px.loc[SESSIONS[-3], ic.SW[4]] = np.nan
    obs = ic.evaluate(px, amount, ew)
    lines = industry_lines(obs, str(DAY), -1)
    assert lines[-1] == "申万翻多五日｜缺报（缺 2026-12-10 行情）"
    assert sum("目标" in s for s in lines) == 3
    px.loc[SESSIONS[-3], ic.SW[4]] = 100.
    assert "第 3/5 日" in industry_lines(ic.evaluate(px, amount, ew), str(DAY), -1)[-1]


def test_missing_amount_only_suppresses_calm_and_full_index_gap_blocks_all(inputs):
    px, amount, ew = inputs
    amount.iloc[-3] = np.nan
    lines = industry_lines(ic.evaluate(px, amount, ew), str(DAY), -1)
    assert "成交额不齐" in lines[3] and sum("目标" in s for s in lines) == 3
    px.loc[SESSIONS[-1], ic.INDEX] = 0
    lines = industry_lines(ic.evaluate(px, amount, ew), str(DAY), -1)
    assert len(lines) == 4 and all("缺报" in s for s in lines)


def test_progress_tracks_sessions_even_if_ew_was_already_long():
    ew = pd.Series([1, 1, 1, -1, -1, -1, 0, -1], index=SESSIONS)
    triggers = pd.Series([False, True, False, False, True, False, False, False], index=SESSIONS)
    assert ic.five_day(ew[:3], triggers[:3])["age"] == 2
    assert ic.five_day(ew[:6], triggers[:6])["age"] == 5
    assert ic.five_day(ew[:7], triggers[:7]) == {"age": 0, "target": 0, "start": None}


def test_delivered_report_and_morning_check(tmp_path, inputs):
    obs = ic.evaluate(*inputs)
    status = {"steps": [{"step": "futures_challengers", "status": "OK"}]}
    ew = SimpleNamespace(value="-0.2", last_date=str(DAY), position=-1)
    row = dict(date=str(DAY), fill=str(FILL), ew_score=-0.2, incumbent=-1, industry=obs,
               efficiency=dict(cut=True, value=.2, threshold=.1, target=-.5),
               earnings=dict(cut=False, value=-1., threshold=0., target=-1, snapshot=str(DAY),
                             expected=str(DAY), delayed=False))

    def body():
        write_json(tmp_path / REFERENCE / f"{DAY}.json", row)
        lines = challenger_lines(tmp_path, status, str(DAY), ew)
        return "\n".join([f"风格择时 信号日 {DAY}｜链路 OK", *lines,
                          f"已推送企业微信（信号日 {DAY}，1500 字节）"])

    report = body()
    assert check_message(report, DAY, FILL) == "齐报 6/6"
    assert "目标有误" in check_message(report.replace("满多｜分歧", "满空｜分歧"), DAY, FILL)
    assert "回执" in check_message(report.split("已推送")[0], DAY, FILL)
    assert "日期" in check_message(report, DAY, DAY)
    obs["sw"] = {"gap": "2026-12-09"}
    assert check_message(body(), DAY, FILL) == "⚠ 申万翻多五日缺报"
    obs["citic"]["calm"]["start"] = "2026-12-11"
    assert "中信缓和五日缺报" in check_message(body(), DAY, FILL)
    obs["citic"]["switch"] = -1
    assert "中信整段切换缺报" in check_message(body(), DAY, FILL)
    row["ew_score"] = -.1
    assert body().count("缺报") == 6 and "｜目标" not in body()
    row["ew_score"] = -.2
    status["steps"][0]["status"] = "UNAVAILABLE"
    assert all(name + "｜缺报" in body() for name in LABELS)


@pytest.mark.parametrize("data", [None, {"error": "sensitive"}, {"sessions": []}, []])
def test_invalid_record_does_not_leak_or_drop_other_messages(data):
    assert industry_lines(data, str(DAY), 1) == [s + "｜缺报" for s in LABELS]
