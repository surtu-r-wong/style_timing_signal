"""Verify the most recent due 20:30 message for the office morning watchdog."""

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backtest.data import _connect
from deploy.daily_signals import industry_report
from signals.common.config import load_db_config

START = date(2026, 12, 1)
POSITION = r"(?:满多|满空|半空|空仓)"


def due_dates(cursor, morning):
    cursor.execute("""SELECT calendar_date,is_business_day FROM data_manager.business_calendar
                      WHERE calendar_id='CN' AND calendar_date BETWEEN %s AND %s ORDER BY 1""",
                   (morning - timedelta(days=35), morning + timedelta(days=25)))
    rows = dict(cursor.fetchall())
    prior = max(d for d, trading in rows.items() if trading and d < morning)
    fill = min(d for d, trading in rows.items() if trading and d > prior)
    if any(rows.get(prior + timedelta(days=i)) is None for i in range((fill - prior).days + 1)):
        raise ValueError("交易日历不完整")
    return prior, fill


def check_message(log, day, fill):
    received = None
    lines = None
    for line in log.splitlines():
        if line.startswith("风格择时 信号日 "):
            lines = [] if line == f"风格择时 信号日 {day}｜链路 OK" else None
        elif lines is not None and line.startswith("已推送企业微信"):
            if line.startswith(f"已推送企业微信（信号日 {day}，"):
                received = lines
            lines = None
        elif lines is not None:
            lines.append(line)
    if received is None:
        return "⚠ 无当日晚报成功回执"
    headers = [s for s in received if s.startswith("【股指挑战者】")]
    if len(headers) != 1 or not re.fullmatch(rf"【股指挑战者】{fill} 收盘模拟目标｜现役 (?:满多|满空|空仓)", headers[0]):
        return ("⚠ 挑战者缺报或目标日期不符" if day >= industry_report.START
                else "⚠ IF、盈利缺报或目标日期不符")
    issues = []
    for label, short in (("IF 路径效率", "IF"), ("共同盈利修订", "盈利")):
        found = [s for s in received if s.startswith(label + "｜")]
        if len(found) != 1 or not re.search(rf"｜目标 {POSITION}$", found[0]):
            issues.append(short + "缺报")
        elif label == "IF 路径效率" and not re.fullmatch(
                rf"IF 路径效率｜\d+\.\d+／中位 \d+\.\d+｜目标 {POSITION}", found[0]):
            issues.append(short + "读数无效")
        elif label == "共同盈利修订":
            if "暂缺，沿用上期" in found[0]:
                issues.append("盈利用旧快照")
                continue
            match = re.fullmatch(rf"共同盈利修订｜[+-]\d+\.\d+（快照 (\d{{4}}-\d\d-\d\d)）｜目标 {POSITION}", found[0])
            if not match or date.fromisoformat(match[1]) > day:
                issues.append("盈利读数无效")
    if day >= industry_report.START:
        issues.extend(industry_report.delivery_issues(received, headers[0].split()[-1]))
    if issues:
        return "⚠ " + "、".join(issues)
    return "齐报 6/6" if day >= industry_report.START else "齐报 2/2"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--morning", type=date.fromisoformat,
                        default=datetime.now(ZoneInfo("Asia/Shanghai")).date())
    parser.add_argument("--logs", type=Path, default=ROOT / "logs")
    args = parser.parse_args()
    try:
        with closing(_connect(load_db_config())) as conn:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                prior, fill = due_dates(cur, args.morning)
        if prior < START:
            print(f"股指挑战者｜首期应报 {START:%m-%d}")
            return 0
        path = args.logs / f"daily_signals_{prior:%Y%m%d}.log"
        outcome = check_message(path.read_text(), prior, fill) if path.is_file() else "⚠ 缺晚报日志"
        print(f"股指挑战者 {prior:%m-%d}｜{outcome}")
        return int("⚠" in outcome)
    except Exception as exc:
        print(f"股指挑战者｜⚠ 无法核对（{type(exc).__name__}）")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
