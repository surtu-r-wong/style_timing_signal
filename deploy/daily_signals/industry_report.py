"""Display and verify the four simulated industry targets under the dated futures header."""
from datetime import date
import math
import re

START = date(2026, 12, 14)
LABELS = ("中信整段切换", "中信翻多五日", "中信缓和五日", "申万翻多五日")
POSITIONS = {-1: "满空", 0: "空仓", 1: "满多"}


def missing_lines():
    return [label + "｜缺报" for label in LABELS]


def gap_note(block, day):
    if "gap" in block:
        gap = date.fromisoformat(block["gap"])
        if gap <= day:
            return f"（缺 {gap} 行情）"
    return ""


def industry_lines(data, as_of, ew):
    """Fail closed per candidate. Only computed and verified values enter the message."""
    missing = missing_lines()
    try:
        day = date.fromisoformat(as_of)
        if "gap" in data:
            return [line + gap_note(data, day) for line in missing]
        dates = [date.fromisoformat(s) for s in data["sessions"]]
        bull, calm = data["bull"], data["relief"]
        if (len(dates) != 5 or sorted(set(dates)) != dates or dates[-1] != day
                or type(bull) is not int or bull not in (0, 1)
                or (calm is not None and type(calm) is not bool)):
            return missing
    except (KeyError, TypeError, ValueError, OverflowError):
        return missing
    state = "牛市" if bull else "熊市"
    shock = "冲击读数缺失" if calm is None else ("冲击缓和" if calm else "冲击未缓和")
    lines = [f"【行业观察】{state}｜今日{shock}"]
    for i, label in enumerate(LABELS):
        try:
            item = data["sw" if i == 3 else "citic"]
            if "gap" in item:
                lines.append(missing[i] + gap_note(item, day))
                continue
            score, flip = item["score"], item["flip"]
            if (type(score) not in (int, float) or not math.isfinite(score) or abs(score) > 1
                    or type(flip) is not bool or (flip and (bull or score <= 0))):
                raise ValueError
            if i == 0:
                target = item["switch"]
                expected = ew if bull else (int(score > 0) - int(score < 0))
                detail = f"行业 {score:+.4f}"
            else:
                block = item["calm" if i == 2 else "five"]
                if i == 2 and (calm is None or "error" in block):
                    lines.append(missing[i] + "（成交额不齐）")
                    continue
                age, start, target = block["age"], block["start"], block["target"]
                triggered = flip and (i != 2 or calm)
                if (type(age) is not int or not 0 <= age <= 5
                        or start != (dates[-age].isoformat() if age else None)
                        or (age == 1 and not triggered) or (age == 0 and triggered)):
                    raise ValueError
                expected = 1 if age else ew
                detail = f"第 {age}/5 日" if age else "随现役"
                if i == 3:
                    detail = f"行业 {score:+.4f} · " + detail
            if type(target) is not int or target != expected:
                raise ValueError
            relation = "一致" if target == ew else "分歧"
            lines.append(f"{label}｜{detail}｜目标 {POSITIONS[target]}｜{relation}")
        except (KeyError, ValueError, TypeError, OverflowError):
            lines.append(missing[i])
    return lines


def delivery_issues(lines, incumbent):
    """Check the actual delivered text including the direction relative to EW."""
    issues = []
    for i, label in enumerate(LABELS):
        found = [s for s in lines if s.startswith(label + "｜")]
        detail = r"行业 [+-][01]\.\d{4}" if i in (0, 3) else ""
        if i == 3:
            detail += " · "
        if i:
            detail += r"(?:随现役|第 [1-5]/5 日)"
        match = re.fullmatch(label + "｜" + detail + r"｜目标 (满多|满空|空仓)｜(一致|分歧)",
                             found[0]) if len(found) == 1 else None
        if not match:
            issues.append(label + "缺报")
        elif ((match[1] == incumbent) != (match[2] == "一致")
              or (i and match[1] != (incumbent if "随现役" in found[0] else "满多"))):
            issues.append(label + "目标有误")
    return issues
