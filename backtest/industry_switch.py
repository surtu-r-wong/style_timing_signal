"""Frozen long/short selector shared by the historical study and prospective log."""
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.industry_hierarchy_cycle import baskets
from signals.equal_weight.generate_signal import calculate_contrast_equal_weight_signal

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "backtest/output/runs"
BREADTH = RUNS / "20261210-breadth-index-quadrants"
INDUSTRIES = RUNS / "20261209-industry-hierarchy-returns"
BASE = RUNS / "20261208-industry-cycle-r2/inputs"
INDEX = "000985.CSI"
CUTOFF = "2026-12-08"
PLAN = ROOT / "docs/plans/2026-12-13-industry-bear-reversals.md"


def confirmed_regime(close):
    """Use the confirmation date, never the high/low date."""
    if (close.empty or not close.index.is_unique or not close.index.is_monotonic_increasing
            or not np.isfinite(close).all() or (close <= 0).any()):
        raise ValueError("invalid index close history")
    peak = trough = close.iloc[0]
    state = np.nan
    result = []
    for price in close:
        if state != 0:
            peak = max(peak, price)
        if state != 1:
            trough = min(trough, price)
        if state != 0 and price <= .8 * peak:
            state, trough = 0, price
        elif state != 1 and price >= 1.2 * trough:
            state, peak = 1, price
        result.append(state)
    return pd.Series(result, index=close.index, name="bull")


def select(regime, incumbent, industry):
    if not regime.index.equals(incumbent.index) or not industry.index.equals(incumbent.index):
        raise ValueError("unaligned signals")
    if (not incumbent.isin([-1, 0, 1]).all() or not industry.dropna().isin([-1, 0, 1]).all()
            or not regime.dropna().isin([0, 1]).all()):
        raise ValueError("invalid signals")
    return incumbent.astype(float).where(~(regime.eq(0) & industry.notna()), industry)


def leg_scores(legs):
    nav = (1 + legs[["top", "stable"]]).cumprod()
    return calculate_contrast_equal_weight_signal(nav, 20, 40, 5)


def industry_signal(returns):
    """Call separately for each edition. An interrupted pair restarts its burn-in."""
    if not returns.index.is_unique or not returns.index.is_monotonic_increasing:
        raise ValueError("invalid industry calendar")
    groups, rosters = baskets(returns, 252, [8])
    legs = groups[8][["top", "stable"]].copy()
    valid = legs.notna().all(axis=1)
    legs["score"] = legs["raw"] = np.nan
    for _, part in legs[valid].groupby((~valid).cumsum()[valid]):
        if len(part) <= 138:
            continue
        scores = leg_scores(part)
        legs.loc[part.index, "raw"] = scores.factor_value_raw
        legs.loc[part.index[138:], "score"] = scores.factor_value.iloc[138:].round(4)
    legs["industry"] = np.sign(legs.score)
    return legs, {r["first_return"].to_period("M"): r for r in rosters}
