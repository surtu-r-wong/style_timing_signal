"""Freeze version-specific industry return panels from the office's December delivery."""
import argparse
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from backtest.data import _connect
from backtest.industry_cycle_inputs import ROOT
from backtest.run_manifest import artifact_record, write_manifest
from signals.common.config import load_db_config


OFFICE = Path("/home/elfbob/claude-code/data_manager/findings/2026-12-09-style-timing-industry-hierarchies/delivery")
BASELINE = ROOT / "backtest/output/runs/20261208-industry-cycle-r2/inputs"
OFFICE_FILES = [
    "industry_closes.csv.gz", "sw_edition_price_coverage.csv", "citic_2013_price_coverage.csv",
    "citic_revision_index_coverage.csv", "price_visibility.csv", "cni_announced_members.csv.gz",
    "official_dated_members_normalized.csv.gz", "wind_dated_members.csv.gz",
    "cni_2012_issuer_catalog.csv", "cni_2019_issuer_catalog.csv",
]


def native_panels(office, dates):
    chunks = []
    for part in pd.read_csv(office / OFFICE_FILES[0], usecols=["index_code", "trade_date", "close"],
                            dtype={"index_code": str}, chunksize=125000):
        part["trade_date"] = pd.Categorical(part.trade_date, dates.strftime("%Y-%m-%d"))
        if part.trade_date.isna().any() or not (np.isfinite(part.close) & part.close.gt(0)).all():
            raise ValueError("unexpected date or invalid close in office delivery")
        chunks.append(part)
    data = pd.concat(chunks, ignore_index=True)
    px = data.pivot(index="trade_date", columns="index_code", values="close").reindex(dates.strftime("%Y-%m-%d"))
    px.index = dates
    del data, chunks

    def segment(family, version, begin, end, roster, classes):
        panel = px.reindex(columns=roster).loc[begin:end]
        if panel.columns.has_duplicates:
            raise ValueError(f"duplicate industry mapping in {family} {version}")
        return family, version, panel.pct_change(fill_method=None), classes

    sw = pd.read_csv(office / "sw_edition_price_coverage.csv", dtype=str)
    allow = {"dictionary_listed", "issuer_appendix", "reference_appendix_and_dated_Wind_observation",
             "reference_appendix_and_same_2014_issuer_code_name_index"}
    for (v, level), rows in sw.groupby(["edition", "level"]):
        codes = rows.loc[rows.evidence.isin(allow), "mapped_or_listed_index"].dropna()
        yield segment("SW_L"+level, v, rows.window_start.iloc[0], rows.window_end.iloc[0], codes, len(rows))

    for version, filename, code, start, end in [
        ("2013", "citic_2013_price_coverage.csv", "verified_continuing_index", "2013-08-15", "2019-11-29"),
        ("2020", "citic_revision_index_coverage.csv", "index_code", "2020-01-02", dates[-1]),
    ]:
        df = pd.read_csv(office / filename, dtype=str)
        for level, rows in df.groupby("level"):
            yield segment("CITIC_L"+level, version, start, end, rows[code].dropna(), len(rows))

    meta = pd.read_csv(office / "price_visibility.csv", dtype=str)
    for fam, rows in meta[meta.system_level.str.match(r"^CSI_L[1-4]$|^WIND_8$")].groupby("system_level"):
        panel = px[rows.index_code].copy()
        for r in rows.dropna(subset=["documented_first_publication"]).itertuples():
            panel.loc[panel.index < r.documented_first_publication, r.index_code] = np.nan
        yield fam, "published_series", panel.pct_change(fill_method=None), len(rows)


def stock_returns(calendar):
    """Use each session's close and its own reference close; exclude the first observed print."""
    parts, seen = [], set()
    with closing(_connect(load_db_config())) as con:
        con.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with con.cursor() as cur:
            for year in sorted(set(calendar.year)):
                buf = StringIO()
                statement = cur.mogrify("""
                    COPY (SELECT trade_date, left(ts_code,6), close::float8 / pre_close::float8 - 1
                          FROM stock_selector.stock_daily_price
                          WHERE trade_date BETWEEN %s AND %s AND close>0 AND pre_close>0
                            AND ts_code ~ '^(6[0-9]{5}[.]SH|(0|3)[0-9]{5}[.]SZ|[0-9]{6}[.]BJ)$'
                         ) TO STDOUT WITH CSV""", (f"{year}-01-01", min(f"{year}-12-31", str(calendar[-1].date()))))
                cur.copy_expert(statement.decode(), buf)
                buf.seek(0)
                frame = pd.read_csv(buf, names=["date", "code", "ret"], dtype={"code": str}, parse_dates=["date"])
                wide = frame.pivot(index="date", columns="code", values="ret").sort_index()
                del frame, buf
                for code in set(wide.columns)-seen:
                    wide.at[wide[code].first_valid_index(), code] = np.nan
                seen.update(wide.columns)
                parts.append(wide.reindex(calendar[calendar.year == year]).astype("float32"))
                print("stock returns", year, flush=True)
    return pd.concat(parts)


def mean_by_snapshot(records, returns, levels, end, family, edition):
    """Apply the last published list to following close-to-close returns, replacing it wholesale."""
    snapshots = list(records.groupby("usable", sort=True))
    panels = {level: [] for level in levels}
    coverage = []
    for i, (day, rows) in enumerate(snapshots):
        stop = snapshots[i+1][0] if i+1 < len(snapshots) else end
        trading = returns.index[(returns.index > day) & (returns.index <= stop)]
        if not len(trading):
            continue
        members = rows.set_index("stock_code")[levels]
        if members.index.has_duplicates:
            raise ValueError(f"duplicate constituents in {family} on {day}")
        stock = returns.reindex(index=trading, columns=members.index)
        for level in levels:
            labels = members[level].dropna()
            daily = stock[labels.index].T.groupby(labels, sort=True)
            count = daily.count().T
            means = daily.mean().T
            panels[level].append(means)
            coverage.append(dict(family=family, edition=edition, level=level, usable=day, first=trading[0],
                                 last=trading[-1], names=len(labels), groups=labels.nunique(),
                                 priced_fraction=count.sum(axis=1).mean()/len(labels)))
    return {level: pd.concat(parts) for level, parts in panels.items() if parts}, coverage


def proxies(office, prices):
    cni = pd.read_csv(office / "cni_announced_members.csv.gz", dtype=str)
    # One 2016 attachment spells C0202 in lowercase. Its four-level path identifies the code.
    for level in ("l1", "l2", "l3", "l4"):
        cni[level] = cni[level].str.strip().str.upper()
    for recent, rows in cni.groupby(cni.edition.ge("2019")):
        version = "2019" if recent else "2012"
        catalog = pd.read_csv(office / f"cni_{version}_issuer_catalog.csv", dtype=str)
        for level in range(1,5):
            known = catalog.loc[catalog.level.eq(str(level)), "industry_code"]
            if not rows[f"l{level}"].dropna().isin(known).all():
                raise ValueError(f"unknown CNI code in {version}, level {level}")
    cni["usable"] = pd.to_datetime(cni[["effective_date", "conservative_available_date"]].max(axis=1))
    reg = pd.read_csv(office / "official_dated_members_normalized.csv.gz", dtype=str)
    reg["usable"] = pd.to_datetime(reg.published_date)
    w = pd.read_csv(office / "wind_dated_members.csv.gz", dtype=str)
    w = w[w.system.eq("WICS2024") & w.stock_code.str.endswith((".SH", ".SZ", ".BJ"))]
    w = w.pivot(index=["as_of", "stock_code"], columns="level", values="name").reset_index()
    w["stock_code"] = w.stock_code.str[:6]
    w["usable"] = pd.to_datetime(w.as_of)
    for source, edition, rows, levels, end in [
        ("CNI", "2012", cni[cni.edition.lt("2019")], ["l1","l2","l3","l4"], pd.Timestamp("2019-06-14")),
        ("CNI", "2019", cni[cni.edition.ge("2019")], ["l1","l2","l3","l4"], prices.index[-1]),
        ("CSRC", "2012", reg[reg.publisher.eq("CSRC")], ["section_code", "division_code"], pd.Timestamp("2021-12-31")),
        ("CAPCO", "dated", reg[reg.publisher.eq("CAPCO")], ["section_code","division_code","auxiliary_code"], prices.index[-1]),
        ("WICS", "2024_anchor", w, ["1","2","3","4"], prices.index[-1]),
    ]:
        panels, cover = mean_by_snapshot(rows, prices, levels, end, source, edition)
        for k, panel in panels.items():
            suffix = {"section_code":"L1","division_code":"DIV","auxiliary_code":"MFG_AUX"}.get(k,"L"+k[-1])
            yield source+"_"+suffix+"_EW", edition, panel, [r for r in cover if r["level"] == k]


def freeze(office, baseline, target):
    if target.exists():
        raise FileExistsError(target)
    dates = pd.DatetimeIndex(pd.read_csv(baseline/"closes.csv.gz", usecols=["date"]).date)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)/"panels"
        stage.mkdir()
        roster, coverage = [], []

        def save(family, edition, panel, nodes, kind):
            panel.index.name = "date"
            panel.columns.name = None
            name = f"{family}-{edition}.parquet"
            panel.to_parquet(stage/name)
            roster.append(dict(family=family, edition=edition, file=name, kind=kind, catalog_nodes=nodes,
                               supplied=panel.shape[1], observed=panel.notna().any().sum(),
                               first=panel.index[0], last=panel.index[-1]))

        for f, v, panel, size in native_panels(office, dates):
            save(f, v, panel, size, "native")
        stock = stock_returns(dates)
        for f, v, panel, detail in proxies(office, stock):
            save(f, v, panel, None, "member_equal_weight")
            coverage.extend(detail)
        pd.DataFrame(roster).to_csv(stage/"segments.csv", index=False)
        pd.DataFrame(coverage).to_csv(stage/"member_coverage.csv", index=False)
        write_manifest(stage, dict(office=str(office), office_inputs=[artifact_record(office/n, office) for n in OFFICE_FILES],
                                   snapshot_table="stock_selector.stock_daily_price: close / pre_close - 1", baseline=str(baseline),
                                   code=artifact_record(Path(__file__).resolve(), ROOT),
                                   files=[artifact_record(p,stage) for p in sorted(stage.iterdir())]))
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--office", type=Path, default=OFFICE)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    args = parser.parse_args()
    freeze(args.office, args.baseline, args.output)
