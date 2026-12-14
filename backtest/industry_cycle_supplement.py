"""Complete a frozen industry-cycle snapshot with the missing CSI level-three series."""
import argparse
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import requests

from backtest.industry_cycle_inputs import CSI, ROOT, download_one
from backtest.run_manifest import artifact_record

SHEET = ("https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/"
         "indices/detail/files/zh_CN/{code}factsheet.pdf")


def check_sheet(path, data, series):
    if not path.exists():
        response = requests.get(SHEET.format(code=data["code"]), timeout=(8, 30))
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise ValueError("invalid factsheet for " + data["code"])
        path.write_bytes(response.content)
    doc = subprocess.check_output(["pdftotext", "-layout", str(path), "-"]).decode()
    compact = re.sub(r"\s+", "", doc)
    issued = pd.Timestamp(data["publish_date"])
    if (f"全称{data['name']}指数代码{data['code']}" not in compact or
            f"发布日期{issued.year}年{issued.month}月{issued.day}日" not in compact):
        raise ValueError("factsheet metadata mismatch for " + data["code"])
    report_date = re.search(r"(\d{4})年(\d+)月(\d+)日", doc)
    as_of = pd.Timestamp(*map(int, report_date.groups()))
    lines = doc.splitlines()
    i = next(i for i, s in enumerate(lines) if s.strip() == "收益率")
    labels, values = lines[i+1].split(), lines[i+2].split()
    if len(labels) != len(values):
        raise ValueError("misaligned factsheet returns")
    table = dict(zip(labels, values))
    checks = {}
    for year in (2024, 2025):
        actual = (series.loc[str(year)].iloc[-1] / series.loc[str(year-1)].iloc[-1] - 1) * 100
        printed = float(table[str(year)].removesuffix("%"))
        # Published percentages and downloaded closing levels are independently rounded.
        if abs(actual - printed) > .006:
            raise ValueError(f"{data['code']} {year} return differs from factsheet")
        checks[f"daily_{year}_pct"] = actual
        checks[f"factsheet_{year}_pct"] = printed
    return dict(factsheet_date=as_of.date(), factsheet_url=SHEET.format(code=data["code"]),
                factsheet_sha256=artifact_record(path, path.parent)["sha256"], **checks)


def supplement(parent, output, cache, sheets):
    if output.exists():
        raise FileExistsError(output)
    manifest = json.loads((parent / "manifest.json").read_text())
    if manifest["status"] != "complete" or any(
        artifact_record(parent / rec["path"], parent) != rec for rec in manifest["inputs"]
    ):
        raise ValueError("baseline input integrity check failed")
    baseline = parent / "inputs"
    sources = json.loads((baseline / "sources.json").read_text())
    catalog = pd.read_csv(baseline / "universe.csv", dtype=str, keep_default_na=False)
    present = set(catalog.loc[catalog.family.eq("CSI_L3"), "code"])
    missing = [r["code"] for r in sources["unavailable"] if r["family"] == "CSI_L3"]
    if not missing or len(set(missing)) != len(missing) or set(missing) != set(CSI["CSI_L3"]) - present:
        raise ValueError("missing series do not match the published appendix")
    # Preserve every original price token, including missing values and original precision.
    prices = pd.read_csv(baseline / "closes.csv.gz", index_col="date", dtype=str, keep_default_na=False)
    calendar = pd.DatetimeIndex(prices.index)
    cache.mkdir(parents=True, exist_ok=True)
    sheets.mkdir(parents=True, exist_ok=True)
    coverage, additions, documents = [], [], []
    for code in missing:
        data = download_one(code, calendar, cache)
        series = pd.Series(data["close"], dtype=float)
        series.index = pd.DatetimeIndex(series.index)
        expected = calendar[calendar >= data["publish_date"]]
        if (data["code"] != code or code in prices or not series.index.equals(expected)
                or not np.isfinite(series).all() or not series.gt(0).all()):
            raise ValueError(f"{code} series fails the baseline calendar or price checks")
        pdf = sheets / f"{code}factsheet.pdf"
        check = check_sheet(pdf, data, series)
        row = dict(code=code, name=data["name"], family="CSI_L3", publish_date=data["publish_date"])
        coverage.append(dict(**row, first=series.index[0].date(), last=series.index[-1].date(),
                             expected=len(expected), observed=len(series), **check))
        additions.append(row)
        documents.append(pdf)
        prices[code] = series.set_axis(series.index.strftime("%Y-%m-%d")).reindex(prices.index)
        sources["csi_requests"][code] = data["requests"]
    sources["unavailable"] = [r for r in sources["unavailable"] if r["family"] != "CSI_L3"]
    sources["supplement"] = dict(parent=artifact_record(parent / "manifest.json", ROOT),
                                 added=missing, code=artifact_record(Path(__file__).resolve(), ROOT))
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / "inputs"
        shutil.copytree(baseline, target)
        pd.concat([catalog, pd.DataFrame(additions)], ignore_index=True).to_csv(target / "universe.csv", index=False)
        prices.to_csv(target / "closes.csv.gz")
        pd.DataFrame(coverage).to_csv(target / "level3_coverage.csv", index=False)
        (target / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=2))
        with zipfile.ZipFile(target / "level3_factsheets.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for pdf in documents:
                archive.write(pdf, pdf.name)
        target.rename(output)
    print(f"{len(missing)} series, {sum(r['observed'] for r in coverage)} closes, {len(present | set(missing))} level-three indices")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("parent", "output", "cache", "sheets"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    args = parser.parse_args()
    supplement(args.parent.resolve(), args.output, args.cache, args.sheets)
