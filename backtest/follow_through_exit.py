"""Replay the exit of a newly added index tranche on the frozen holdout events."""
import csv
from collections import defaultdict
from math import isclose
from pathlib import Path
from statistics import mean

RUN = Path(__file__).resolve().parent / "output/runs/20261208-follow-through-r1"


def compare_exits(run):
    bars = defaultdict(dict)
    with (run / "inputs/bars.csv").open() as source:
        for bar in csv.DictReader(source):
            bars[bar["code"]][bar["day"]] = bar

    returns = defaultdict(list)
    with (run / "outputs/events.csv").open() as source:
        for event in csv.DictReader(source):
            if (event["arm"], event["period"], event["status"]) != ("ftd", "holdout", "mature"):
                continue
            code = event["code"]
            series = bars[code]
            days = sorted(day for day in series if event["entry_day"] <= day <= event["end20"])
            if len(days) != 20 or days[0] != event["entry_day"] or days[-1] != event["end20"]:
                raise ValueError(f"Incomplete window for {code} on {event['signal']}")
            entry = float(series[days[0]]["open"])
            last_close = float(series[days[-1]]["close"])
            signal_low = float(event["signal_low"])
            breach = next((i for i, day in enumerate(days) if float(series[day]["close"]) < signal_low), None)
            hold = last_close / entry - 1
            if not isclose(hold, float(event["ret20"]), abs_tol=1e-10) or (
                (breach is not None) != (event["failed20"] == "True")
            ):
                raise ValueError(f"Frozen event mismatch for {code} on {event['signal']}")
            exit_price = last_close
            if breach is not None and breach + 1 < len(days):
                exit_price = float(series[days[breach + 1]]["open"])
            returns[code].append((hold, exit_price / entry - 1))
    return returns


if __name__ == "__main__":
    print("code,events,hold_mean,exit_mean,hold_positive,exit_positive")
    for code, values in sorted(compare_exits(RUN).items()):
        hold, exit_returns = zip(*values)
        print(f"{code},{len(values)},{mean(hold):.2%},{mean(exit_returns):.2%},"
              f"{sum(r > 0 for r in hold)},{sum(r > 0 for r in exit_returns)}")
