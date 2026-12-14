"""Test monthly industry leaders against stable industries and laggards on both timing pools."""
import argparse
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.data import _expiry_from_symbol
from backtest.industry_cycle_inputs import CHECK, ROOT, SPOT
from backtest.intraday_flow_pilot import batch_close_ledgers, prepare_close_market
from backtest.metrics import ANN, ann_return, max_drawdown, sharpe
from backtest.momentum_scan import momentum_pair_factor
from backtest.run_manifest import artifact_record, write_manifest
from signals.equal_weight.generate_signal import calculate_contrast_equal_weight_signal

LOOKBACKS = (63, 126, 252)
SIZES = (1, 2, 3, 5, 8)
PRIMARY = "CITIC_L1_126_3_stable"
BASE = {"spot": "slope20_longflat", "futures": "equal_weight_symmetric"}


def monthly_baskets(prices, lookback, n):
    """Apply month-end ranks to next month's returns only, including the partial last month."""
    prices = prices.sort_index(axis=1)
    if not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("invalid sector calendar")
    ret = prices.pct_change(fill_method=None)
    trailing = prices.div(prices.shift(lookback)).sub(1)
    vol = ret.rolling(lookback).std()
    dates = prices.index
    starts = np.flatnonzero(np.r_[True, dates.to_period("M")[1:] != dates.to_period("M")[:-1]])
    legs = pd.DataFrame(np.nan, index=dates, columns=["top", "stable", "bottom"])
    rosters = []
    for i, end in zip(starts[1:], [*starts[2:], len(dates)]):
        rank = trailing.iloc[i-1].dropna()[vol.iloc[i-1].dropna().index]
        if len(rank) < 2*n:
            continue
        order = rank.sort_values(ascending=False, kind="stable").index
        groups = {"top": order[:n], "bottom": order[-n:],
                  "stable": vol.iloc[i-1][rank.index].sort_values(kind="stable").index[:n]}
        for leg, codes in groups.items():
            daily = ret.iloc[i:end][codes]
            if daily.isna().any().any():
                raise ValueError(f"missing held industry quote after {dates[i-1]}")
            legs.loc[daily.index, leg] = daily.mean(axis=1)
        rosters.append(dict(ranked_on=dates[i-1], first_return=dates[i], eligible=len(rank),
                            **{k: "|".join(v) for k, v in groups.items()},
                            stable_overlap=len(set(groups["top"]) & set(groups["stable"]))))
    legs = legs.loc[legs.first_valid_index():] if legs.notna().any().any() else legs.iloc[:0]
    if legs.isna().any().any():
        raise ValueError("interruption after basket inception")
    return legs, rosters


def score_pair(legs, comparator):
    prices = (1 + legs[["top", comparator]]).cumprod()
    pairs = [("top", comparator)]
    slope = momentum_pair_factor(prices, pairs, "slope", 20, 0, 120, 0)
    ew = calculate_contrast_equal_weight_signal(prices, 20, 40, 5).factor_value
    # Ignore partial-window scores. A common burn-in also aligns the two pools.
    return {"spot": slope.iloc[138:].round(4), "futures": ew.iloc[138:].round(4)}


def futures_market(quotes, index):
    dates = index[index >= quotes.date.min()]
    if not dates.equals(pd.DatetimeIndex(quotes.date.unique())):
        raise ValueError("incomplete contract calendar")
    weights = pd.DataFrame({"IC": 1., "IM": 0.}, index=dates)
    first_im = quotes.loc[quotes.symbol.str.startswith("IM"), "date"].min()
    weights.loc[dates > first_im, :] = .5
    expiries = {}
    for sym in quotes.symbol.unique():
        nominal = pd.Timestamp(_expiry_from_symbol(sym))
        i = dates.searchsorted(nominal)
        expiries[sym] = dates[i] if i < len(dates) else nominal
    return prepare_close_market(quotes, dates, weights, expiries)


def spot_account(signals, market):
    """Next-close execution: old exposure earns today's return, new position trades at close."""
    fill = signals.shift(1, fill_value=0.)
    held = fill.shift(1, fill_value=0.)
    turn = (fill - held).abs()
    return held.mul(market, axis=0) - .0003 * turn, turn


def market_forward(market, days=20):
    nav = (1 + market).cumprod()
    return nav.shift(-days-1) / nav.shift(-1) - 1


def calculate_accounts(scores, pool, incumbents, market, futures):
    index = scores.index
    inc = incumbents[BASE[pool]].reindex(index)
    if inc.loc[scores.dropna(how="all").index].isna().any():
        raise ValueError("missing incumbent on industry signal dates")
    sides = np.sign(scores)
    if pool == "spot":
        sides = sides.clip(lower=0)
    sides["incumbent"] = inc
    sides["always_long"] = 1.
    valid = sides.copy()
    if pool == "spot":
        daily, turn = spot_account(sides.fillna(0.), market)
    else:
        tape = sides.reindex(futures["index"]).fillna(0.)
        daily, turn = {}, {}
        for start in range(0, len(tape.columns), 32):
            books = batch_close_ledgers(futures, tape.iloc[:, start:start+32])
            for name, book in books.items():
                daily[name], turn[name] = book.ret, book.turnover
        daily, turn = pd.DataFrame(daily), pd.DataFrame(turn)
    return valid, daily, turn


def stats(daily, turn, forward, sides):
    weak = sides.le(0)
    up = forward[sides.gt(0)].dropna()
    down = forward[weak].dropna()
    return dict(annual_net=ann_return(daily), sharpe=sharpe(daily), max_dd=max_drawdown(daily),
                cumulative=(1+daily).prod()-1, annual_turnover=turn.mean()*ANN,
                long_share=sides.gt(0).mean(), up_n=len(up), down_n=len(down),
                next20_up=up.mean(), next20_down=down.mean(), next20_gap=up.mean()-down.mean())


def windows(index, common):
    for key, mask in {
        "full": index >= "2016-01-01", "train": (index >= "2016-01-01") & (index < "2021"),
        "validation": (index >= "2021") & (index < "2024"),
        "late": index >= "2024", "all_family_common": index >= common,
    }.items():
        days = index[mask]
        if len(days):
            yield key, days


def evaluate(inputs, out):
    read = lambda name: pd.read_csv(inputs / name, index_col="date", parse_dates=True)
    prices, incumbents = read("closes.csv.gz"), read("incumbents.csv")
    catalog = pd.read_csv(inputs / "universe.csv", dtype={"code": str})
    specs, all_rosters = [], []
    scores = {pool: {} for pool in BASE}
    for family, group in catalog.groupby("family"):
        panel = prices[group.code]
        for length in LOOKBACKS:
            for n in SIZES:
                if n*2 > len(group):
                    continue
                legs, roster = monthly_baskets(panel, length, n)
                all_rosters.append(pd.DataFrame(roster).assign(family=family, lookback=length, n=n))
                for comparator in ("stable", "bottom"):
                    name = f"{family}_{length}_{n}_{comparator}"
                    specs.append(dict(rule=name, family=family, lookback=length, n=n, comparator=comparator))
                    for pool, score in score_pair(legs, comparator).items():
                        scores[pool][name] = score
        print(f"ranked {family}", flush=True)
    specs = pd.DataFrame(specs).set_index("rule")
    pd.concat(all_rosters).to_csv(out / "monthly_rosters.csv.gz", index=False)
    market = prices[SPOT].pct_change(fill_method=None).mean(axis=1, skipna=False)
    quotes = pd.read_csv(inputs / "contracts.csv.gz", parse_dates=["date"])
    futures = futures_market(quotes, prices.index)
    records = []
    for pool in BASE:
        panel = pd.DataFrame(scores[pool]).reindex(prices.index)
        sides, daily, turn = calculate_accounts(panel, pool, incumbents, market, futures)
        # Two prior decisions required for the opening exposure and the first close fill.
        firsts = {family: max(prices.index[prices.index.get_loc(panel[c].first_valid_index())+2]
                              for c in sub.index) for family, sub in specs.groupby("family")}
        for family, sub in specs.groupby("family"):
            start = max(firsts[family], daily.index[0], pd.Timestamp("2016-01-01"))
            for window, days in windows(daily.index[daily.index >= start], max(firsts.values())):
                forward = market_forward(market.loc[:days[-1]]).reindex(days)
                for name in [*sub.index, "incumbent", "always_long"]:
                    rec = stats(daily.loc[days, name], turn.loc[days, name], forward, sides.loc[days, name])
                    records.append(dict(pool=pool, family=family, window=window, rule=name,
                                        start=days[0], end=days[-1], sessions=len(days), **rec))
        # Compact daily archive for independent verification and new predeclared comparisons.
        for label, values in (("side", sides), ("net", daily)):
            values.loc["2015":].to_csv(out / f"{pool}_{label}.csv.gz", float_format="%.12g")
    grid = pd.DataFrame(records).merge(specs.drop(columns="family"), on="rule", how="left")
    keys = ["pool", "family", "window"]
    refs = grid.loc[grid.rule.eq("incumbent"), keys + ["sharpe", "annual_net"]]
    grid = grid.merge(refs, on=keys, suffixes=("", "_base"), validate="many_to_one")
    grid["delta_sharpe"] = grid.sharpe - grid.sharpe_base
    grid["delta_annual_net"] = grid.annual_net - grid.annual_net_base
    grid.to_csv(out / "grid.csv", index=False)
    # Only mature families with the complete two early windows can enter selection.
    rows = []
    for pool in BASE:
        sub = grid[grid.pool.eq(pool) & grid.rule.isin(specs.index)]
        early = sub[(sub.window.eq("train") & sub.start.lt("2016-02-01")) |
                    (sub.window.eq("validation") & sub.start.lt("2021-02-01"))]
        ranks = early.pivot(index="rule", columns="window", values="delta_sharpe").dropna()
        best = ranks.min(axis=1).sort_values(ascending=False, kind="stable").index[0]
        for reason, name in (("primary", PRIMARY), ("early_selected", best)):
            rows.append(sub[sub.rule.eq(name)].assign(selection=reason))
    pd.concat(rows).to_csv(out / "fixed_comparisons.csv", index=False)
    checks = []
    for vendor in CHECK:
        issuer = vendor.split(".")[0]
        both = prices[[issuer, vendor]].dropna()
        diff = both.iloc[:, 0].div(both.iloc[:, 1]).sub(1).abs()
        checks.append(dict(issuer=issuer, local=vendor, start=both.index[0], end=both.index[-1],
                           sessions=len(both), median_abs_bp=diff.median()*1e4, max_abs_bp=diff.max()*1e4,
                           return_corr=both.pct_change(fill_method=None).corr().iloc[0, 1]))
    pd.DataFrame(checks).to_csv(out / "source_checks.csv", index=False)


def run(inputs, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "run"
        inp, out = stage / "inputs", stage / "outputs"
        shutil.copytree(inputs, inp)
        out.mkdir()
        evaluate(inp, out)
        code = ["backtest/industry_cycle.py", "backtest/industry_cycle_inputs.py", "backtest/data.py",
                "backtest/momentum_scan.py", "backtest/metrics.py", "backtest/intraday_flow_pilot.py",
                "signals/equal_weight/generate_signal.py", "backtest/run_manifest.py"]
        write_manifest(stage, dict(status="complete", primary=PRIMARY, cost_bps=3, periods=LOOKBACKS,
                                   sizes=SIZES, inputs=[artifact_record(p, stage) for p in sorted(inp.iterdir())],
                                   outputs=[artifact_record(p, stage) for p in sorted(out.iterdir())],
                                   code=[artifact_record(ROOT / p, ROOT) for p in code]))
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.inputs, args.output)
