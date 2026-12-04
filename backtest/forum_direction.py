"""Long/cash index timing using only the three available index-forum sentiment scores."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.forum_volatility import ANCHOR, CUTOFF, HUB, OUT, SCOPES, close_time, load_spot_panel
from backtest.metrics import max_drawdown

RULES = ["contrarian", "momentum"]
SECOND_HALF = pd.Timestamp("2026-05-07")
DECEMBER_ARCHIVE = "f75c5dba40130742f6cf5840bc153e7ed2088f1521a1d85be12fc52985f88b38"


def read_scores(path):
    raw = path.read_bytes()
    if path.stem != "91stock-" + hashlib.sha256(raw).hexdigest():
        raise ValueError(f"archive hash differs from filename: {path.name}")
    live = json.loads(raw)["live"]
    if live["method_version"] != "market-90-social-10-v1":
        raise ValueError("unsupported social score series")
    scores = {}
    for board in live["series"]:
        scope = board["symbol"]
        if scope not in SCOPES:
            continue
        if scope in scores:
            raise ValueError("duplicate board in archive")
        points = pd.DataFrame(board["points"]).set_index("date", verify_integrity=True)
        s = points.social.where(points.social_available.eq(True))
        if not s.dropna().between(0, 100).all():
            raise ValueError("invalid forum score")
        scores[scope] = s
    panel = pd.DataFrame(scores)[SCOPES].sort_index()
    panel.index = pd.to_datetime(panel.index)
    return panel


def signals(score):
    past = score.shift().rolling(60)
    low, high = past.quantile(.20), past.quantile(.80)
    event = pd.Series(np.nan, index=score.index)
    nondegenerate = low.lt(high)
    event.loc[nondegenerate & score.le(low)] = 1.
    event.loc[nondegenerate & score.ge(high)] = 0.
    contrarian = event.ffill().fillna(0.).where(low.notna().cummax())
    fast, slow = score.rolling(5).mean(), score.rolling(20).mean()
    momentum = fast.gt(slow).astype(float).where(slow.notna()).ffill()
    return pd.DataFrame(dict(score=score, low=low, high=high, fast=fast, slow=slow,
                             contrarian=contrarian, momentum=momentum))


def ledger(panel, prices, through):
    sessions = prices.index.to_series()
    if not panel.index.isin(sessions).all():
        raise ValueError("archive contains a non-session date")
    score = panel.mean(axis=1, skipna=False).reindex(sessions.loc[panel.index.min():panel.index.max()].index)
    frame = signals(score)
    frame["fill"] = sessions.shift(-1)
    frame["end"] = sessions.shift(-2)
    prices = prices.astype(float)
    returns = prices.where(prices.gt(0) & np.isfinite(prices)).pct_change(fill_method=None)
    underlying = returns.mean(axis=1, skipna=False)
    frame["market_return"] = underlying.shift(-2)
    mature = frame.end.le(through)
    if frame.loc[mature, "market_return"].isna().any():
        raise ValueError("incomplete matured index returns on the session calendar")
    frame["market_return"] = frame.market_return.where(mature)
    return frame


def net_returns(position, market, fee):
    turnover = position.diff().abs()
    turnover.iloc[0] = abs(position.iloc[0])
    costs = fee * turnover
    # Each measurement window opens from cash and liquidates at the last close.
    net = (1-costs) * (1+position*market)
    net.iloc[-1] *= 1-fee*abs(position.iloc[-1])
    return net-1


def result(frame, rule, bps):
    position, market = frame[rule], frame.market_return
    fee = bps / 10000
    net = net_returns(position, market, fee)
    matched = net_returns(pd.Series(position.mean(), index=position.index), market, fee)
    hold = net_returns(pd.Series(1., index=position.index), market, fee)
    cumulative = lambda r: 100*((1+r).prod()-1)
    # Fraction of cyclic shifts whose gross timing return is at least as high.
    gross = np.dot(position, market)
    shift_fraction = np.mean([np.dot(np.roll(position, k), market) >= gross-1e-12 for k in range(len(frame))])
    return dict(n=len(frame), exposure_pct=100*position.mean(),
                round_trips=int((position.diff().fillna(position.iloc[0]) > 0).sum()),
                net_pct=cumulative(net), matched_pct=cumulative(matched), hold_pct=cumulative(hold),
                edge_pp=cumulative(net)-cumulative(matched), drawdown_pct=100*max_drawdown(net),
                shift_fraction=shift_fraction)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path,
                        default=OUT / f"source/archives/91stock-{DECEMBER_ARCHIVE}.json")
    parser.add_argument("--through", type=pd.Timestamp, default=pd.Timestamp("2026-12-03"))
    parser.add_argument("--daily-csv", type=Path)
    args = parser.parse_args()
    original = read_scores(HUB / f"store/sentiment/archives/91stock-{ANCHOR}.json")
    later = read_scores(args.archive)
    if original.index.max() != CUTOFF:
        raise ValueError("unexpected end of original archive")
    common = original.index.intersection(later.index)
    revisions = ~original.loc[common].eq(later.loc[common]) & ~(original.loc[common].isna() & later.loc[common].isna())
    print(f"Overlap: {len(common)} dates, {int(revisions.sum().sum())} revised scores")
    panel = pd.concat([original, later.loc[later.index > CUTOFF]]).loc[:args.through]
    prices = load_spot_panel(close_time(args.through))
    daily = ledger(panel, prices, args.through)
    if args.daily_csv:
        daily.to_csv(args.daily_csv, index_label="decision")
    valid = daily.dropna(subset=[*RULES, "market_return"])
    periods = {"early": valid.index < SECOND_HALF,
               "late": (valid.index >= SECOND_HALF) & (valid.index <= CUTOFF),
               "original": valid.index <= CUTOFF, "extension": valid.index > CUTOFF}
    rows = []
    for period, mask in periods.items():
        window = valid.loc[mask]
        if not window.empty:
            for rule in RULES:
                for bps in (3, 10):
                    rows.append(dict(period=period, rule=rule, bps=bps, **result(window, rule, bps)))
    print(pd.DataFrame(rows).round(3).to_string(index=False))


if __name__ == "__main__":
    main()
