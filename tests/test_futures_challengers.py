from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from deploy.daily_signals.check_challenger_delivery import check_message, due_dates
from deploy.daily_signals.notify_wechat import challenger_lines
from signals.futures_challengers import REFERENCE, target, write_json


@pytest.mark.parametrize("direction,cut,expected", [
    (1, True, 1), (1, False, 1), (0, True, 0), (-1, False, -1), (-1, True, -0.5),
])
def test_only_negative_direction_can_change(direction, cut, expected):
    assert target(direction, cut) == expected


def test_sent_and_due_for_both_candidates(tmp_path):
    day, fill = date(2026, 12, 4), date(2026, 12, 7)
    status = {"steps": [{"step": "futures_challengers", "status": "OK"}]}
    ew = SimpleNamespace(value="-0.2", last_date=str(day))
    row = dict(date=str(day), fill=str(fill), ew_score=-0.2, incumbent=-1,
               efficiency=dict(cut=True, value=0.20, threshold=0.20, target=-0.5),
               earnings=dict(cut=False, value=0., threshold=0., target=-1, snapshot=str(day),
                             expected=str(day), delayed=False))
    path = tmp_path / REFERENCE / f"{day}.json"
    def message():
        write_json(path, row)
        lines = challenger_lines(tmp_path, status, str(day), ew)
        return "\n".join([f"风格择时 信号日 {day}｜链路 OK", *lines])
    marker = f"\n已推送企业微信（信号日 {day}，628 字节）"
    body = message()
    assert "中位 0.2000｜目标 半空" in body and "｜目标 满空" in body
    assert "中信" not in body and "申万" not in body
    assert check_message(body + marker, day, fill) == "齐报 2/2"
    assert "回执" in check_message(body, day, fill)
    assert "日期" in check_message(body + marker, day, date(2026, 12, 8))
    row["earnings"].update(snapshot="2026-11-30", delayed=True)
    assert "旧快照" in check_message(message() + marker, day, fill)
    row["earnings"] = {"error": "缺盈利"}
    assert check_message(message() + marker, day, fill) == "⚠ 盈利缺报"
    row["efficiency"]["target"] = -1
    assert "IF缺报、盈利缺报" in check_message(message() + marker, day, fill)
    row["date"] = "2026-12-03"
    assert "IF、盈利缺报" in check_message(message() + marker, day, fill)


def test_morning_including_weekends_and_holidays():
    first = date(2026, 12, 3)
    rows = [(first + timedelta(days=i), i in (0, 1, 5)) for i in range(6)]
    cursor = SimpleNamespace(execute=lambda *args: None, fetchall=lambda: rows)
    for day in (date(2026, 12, 5), date(2026, 12, 6), date(2026, 12, 7), date(2026, 12, 8)):
        assert due_dates(cursor, day) == (date(2026, 12, 4), date(2026, 12, 8))
    rows.pop(2)
    with pytest.raises(ValueError, match="交易日历不完整"):
        due_dates(cursor, date(2026, 12, 7))
