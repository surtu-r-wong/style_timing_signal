"""Freeze the industry and account inputs for the industry leadership study."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from backtest.data import _connect
from signals.common.config import load_db_config

ROOT = Path(__file__).resolve().parents[1]
ISSUER = "https://www.csindex.com.cn/csindex-home"
METHOD = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/H30199_Index_Methodology_cn.pdf"
# Published index series in the methodology appendix (2023-10, v1.7).
CSI = {
    "CSI_L1": [str(i) for i in range(932077, 932087)] + ["931775"],
    "CSI_L2": ["399986", "930910", "H30164", "H30166", "H30170", "H30171",
               "H30173", "H30174", "H30175", "H30177", "H30179", "H30182",
               "H30183", "H30184", "H30186", "H30187", "H30196", "H30211",
               *map(str, range(931931, 931942)), "932143", "932144", "932145"],
    "CSI_L3": ["930697", "930911", "H30192", "H30193", "H30195", "H30197",
               "H30199", "H30200", "H30203", "H30204", "H30206", "H30208",
               "H30209", "H30214", "H30215", "H30217", "H30218", "H30219",
               "H30220", "H30221", "H30222", *map(str, range(932087, 932095))],
}
CITIC = [f"CI005{i:03d}.WI" for i in range(1, 31)]
WIND = [f"882{i:03d}.WI" for i in range(1, 9)]
SPOT = ["000905.SH", "000852.SH"]
CHECK = ["399986.SZ", "931775.CSI", "930697.CSI"]


def issuer_series(session, code, start, end, name):
    response = session.get(f"{ISSUER}/perf/index-perf", params={
        "indexCode": code, "startDate": start.strftime("%Y%m%d"), "endDate": end.strftime("%Y%m%d")
    }, timeout=(8, 50))
    response.raise_for_status()
    payload = response.json()
    rows = pd.DataFrame(payload["data"])
    if str(payload["code"]) != "200" or rows.empty or not (
        rows.indexCode.eq(code) & rows.indexNameCnAll.eq(name)
    ).all():
        raise ValueError(f"issuer identity mismatch or missing data for {code}")
    dates = pd.DatetimeIndex(pd.to_datetime(rows.tradeDate, format="%Y%m%d"))
    s = pd.Series(rows.close.to_numpy(dtype=float), index=dates, name=code)
    if not (dates.is_unique and dates.is_monotonic_increasing and
            np.isfinite(s).all() and s.gt(0).all() and dates[0] >= start and dates[-1] <= end):
        raise ValueError(f"invalid issuer prices for {code}")
    return s, {"url": response.url, "sha256": hashlib.sha256(response.content).hexdigest()}


def download_one(code, calendar, cache):
    cached = cache / f"{code}.json"
    if cached.exists():
        return json.loads(cached.read_text())
    with requests.Session() as session:
        session.headers["Referer"] = "https://www.csindex.com.cn/"
        retry = Retry(total=3, backoff_factor=0.6, status_forcelist=(429, 500, 502, 503, 504))
        session.mount("https://", HTTPAdapter(max_retries=retry))
        res = session.get(f"{ISSUER}/indexInfo/index-basic-info/{code}", timeout=(8, 30))
        res.raise_for_status()
        info = res.json()["data"]
        if info["indexCode"] != code:
            raise ValueError(f"incorrect issuer metadata for {code}")
        name = info["indexFullNameCn"]
        issued = pd.Timestamp(info["publishDate"])
        dates = calendar[calendar >= issued]
        s, receipt = issuer_series(session, code, dates[0], dates[-1], name)
        receipts = [receipt]
        missing = dates.difference(s.index)
        for month in missing.to_period("M").unique():
            ix = dates[dates.to_period("M") == month]
            extra, record = issuer_series(session, code, ix[0], ix[-1], name)
            overlap = s.index.intersection(extra.index)
            if not s.loc[overlap].eq(extra.loc[overlap]).all():
                raise ValueError(f"conflicting issuer closes for {code} in {month}")
            s = s.combine_first(extra)
            receipts.append(record)
        s = s.reindex(dates)
        if s.isna().any():
            raise ValueError(f"missing issuer closes for {code}: {list(s.index[s.isna()][:5])}")
        result = dict(code=code, name=name, publish_date=info["publishDate"], requests=receipts,
                      close=dict(zip(s.index.strftime("%Y-%m-%d"), s)))
        temp = cached.with_suffix(".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False))
        temp.replace(cached)
        return result


def optional_series(code, calendar, cache):
    try:
        return download_one(code, calendar, cache)
    except requests.HTTPError as error:
        if error.response.status_code != 403:
            raise
        return dict(code=code, unavailable_url=error.response.url, http_status=403)


def fetch(out, end, cache):
    if out.exists():
        raise FileExistsError(out)
    end = pd.Timestamp(end)
    with closing(_connect(load_db_config())) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("select trade_date,index_code,close::float8 from stock_selector.index_daily "
                        "where index_code=any(%s) and trade_date between '2013-03-06' and %s",
                        (CITIC + WIND + SPOT + CHECK, end.date()))
            local = pd.DataFrame(cur.fetchall(), columns=["date", "code", "close"])
            cur.execute("select trade_date,symbol,close::float8,oi::float8 from public.futures_daily "
                        "where symbol ~ '^(IC|IM)[0-9]{4}([.]CFE)?$' "
                        "and trade_date between '2015-04-16' and %s order by trade_date,symbol", (end.date(),))
            futures = pd.DataFrame(cur.fetchall(), columns=["date", "symbol", "close", "oi"])
    local["date"] = pd.to_datetime(local.date)
    px = local.pivot(index="date", columns="code", values="close").sort_index()
    calendar = px.dropna(subset=SPOT).index
    if not calendar.equals(px.index) or calendar[-1] != end:
        raise ValueError("incomplete benchmark calendar")
    px.loc[px.index < "2020-01-02", "CI005030.WI"] = np.nan
    catalog = [dict(code=c, family=fam, name=c, publish_date=None)
               for fam, codes in (("CITIC_L1", CITIC), ("WIND_8", WIND)) for c in codes]
    folder = cache / f"{calendar[0].date()}_{end.date()}"
    folder.mkdir(parents=True, exist_ok=True)
    columns, receipts, unavailable = {}, {}, []
    for family, codes in CSI.items():
        reader = optional_series if family == "CSI_L3" else download_one
        with ThreadPoolExecutor(max_workers=3) as pool:
            for data in pool.map(lambda code: reader(code, calendar, folder), codes):
                code = data["code"]
                if "unavailable_url" in data:
                    unavailable.append(dict(family=family, **data))
                    continue
                s = pd.Series(data["close"], dtype=float)
                s.index = pd.to_datetime(s.index)
                columns[code] = s
                catalog.append(dict(family=family, **{k: data[k] for k in ("code", "name", "publish_date")}))
                receipts[code] = data["requests"]
        print(f"{family}: {sum(c in columns for c in codes)}/{len(codes)} issuer series", flush=True)
    px = px.join(pd.DataFrame(columns))
    for code in px:
        valid = px[code].dropna()
        if valid.empty or not valid.gt(0).all() or not valid.index.equals(calendar[calendar >= valid.index[0]]):
            raise ValueError(f"invalid calendar for {code}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        dest = Path(tmp) / "snapshot"
        dest.mkdir()
        px.to_csv(dest / "closes.csv.gz")
        futures.to_csv(dest / "contracts.csv.gz", index=False)
        pd.DataFrame(catalog).to_csv(dest / "universe.csv", index=False)
        positions = {}
        for name in ("equal_weight_symmetric", "slope20_longflat"):
            f = ROOT / "output/recommended" / f"{name}.csv"
            positions[name] = pd.read_csv(f, parse_dates=["date"]).set_index("date").position
        pd.DataFrame(positions).reindex(calendar).to_csv(dest / "incumbents.csv")
        (dest / "sources.json").write_text(json.dumps(
            dict(end=str(end.date()), methodology=METHOD, csi_requests=receipts, unavailable=unavailable,
                 local_tables=["stock_selector.index_daily", "public.futures_daily"]),
            indent=2, ensure_ascii=False))
        dest.rename(out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--cache", type=Path, required=True)
    a = p.parse_args()
    fetch(a.output, a.end, a.cache)
