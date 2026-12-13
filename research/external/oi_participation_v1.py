"""Q1 2024 public data only. PYTHONPATH=worker python research/external/oi_participation_v1.py DIR.

Default mode audits coverage without evaluating any positions. Pass --trials with
the combined family size only once the project's reservation has been logged.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import requests

from combinations_20261212 import history
from inventory_v1 import replay, verdict

STUDY = "oi-participation-v1"
ROOT = "https://data.binance.vision/data/"
DATES = pd.date_range("2024-01-01", "2024-04-01", inclusive="left", tz="UTC")
HOURS = pd.date_range("2024-01-01", "2024-04-01", freq="h", inclusive="left", tz="UTC")


def download(folder, path):
    name, remote = path
    zipfile = folder / (name + ".zip")
    checksum = folder / (name + ".sha256")
    if zipfile.exists() and checksum.exists():
        digest = sha256(zipfile.read_bytes()).hexdigest()
        if digest == checksum.read_text().strip():
            return name, digest
    for attempt in range(3):
        try:
            expected = requests.get(ROOT + remote + ".CHECKSUM", timeout=(5, 22))
            expected.raise_for_status()
            archive = requests.get(ROOT + remote, timeout=(5, 25))
            archive.raise_for_status()
            digest = sha256(archive.content).hexdigest()
            if digest != expected.text.split()[0].lower() or len(archive.content) > 2_000_000:
                raise ValueError(f"Bad archive {name}")
            zipfile.write_bytes(archive.content)
            checksum.write_text(digest)
            return name, digest
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def collect(folder, paths):
    folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        return dict(pool.map(lambda item: download(folder, item), paths))


def price_paths():
    for month in ("2024-01", "2024-02", "2024-03"):
        yield "spot-" + month, f"spot/monthly/klines/ETHUSDT/1h/ETHUSDT-1h-{month}.zip"
        for kind in ("klines", "markPriceKlines", "fundingRate"):
            interval = "" if kind == "fundingRate" else "/1h"
            tag = "fundingRate" if kind == "fundingRate" else "1h"
            yield f"{kind}-{month}", f"futures/um/monthly/{kind}/ETHUSDT{interval}/ETHUSDT-{tag}-{month}.zip"


def align_oi(rows):
    labels = pd.to_datetime(rows.create_time, utc=True, errors="coerce")
    values = pd.to_numeric(rows.sum_open_interest, errors="coerce")
    keep = (rows.symbol.eq("ETHUSDT") & ~labels.duplicated(keep=False)
            & np.isfinite(values) & values.gt(0))
    clean = pd.Series(values[keep].to_numpy(), index=labels[keep])
    # Hourly bars are labeled by their opening instant. Use hh:50, never hh+1:00.
    return clean.reindex(HOURS + pd.Timedelta(minutes=50)).reset_index(drop=True)


def signal(spot, futures, oi):
    ratio = (spot.v.where(spot.v > 0).rolling(3).sum()
             / futures.volume.where(futures.volume > 0).rolling(3).sum())
    elevated = ratio > ratio.shift().rolling(72).quantile(.75)
    return elevated & oi.rolling(4).count().eq(4) & (oi < oi.shift(3))


def study(folder, trials=None):
    dates = DATES.strftime("%Y-%m-%d")
    digests = collect(folder, [(f"oi-{day}", f"futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-{day}.zip")
                               for day in dates])
    records = pd.concat([pd.read_csv(folder / f"oi-{day}.zip",
                                     usecols=["create_time", "symbol", "sum_open_interest"])
                         for day in dates], ignore_index=True)
    oi = align_oi(records)
    output = {"study": STUDY, "usable": int(oi.count()), "expected": len(HOURS),
              "coverage": float(oi.notna().mean()), "archives": digests,
              "unavailable_utc": (HOURS[oi.isna()] + pd.Timedelta(minutes=50)).strftime(
                  "%Y-%m-%dT%H:%MZ").tolist()}
    if output["coverage"] < .99:
        return {**output, "status": "insufficient_coverage"}
    if trials is None:
        return {**output, "status": "inputs_ready"}
    if trials < 51711:
        raise ValueError("Use at least the preregistered combined trial count")
    audit = json.loads(Path(__file__).with_name("oi_participation_v1_audit.json").read_text())
    if output["archives"] != audit["archives"] or output["unavailable_utc"] != audit["unavailable_utc"]:
        raise ValueError("Open interest inputs changed since audit")
    digests.update(collect(folder, price_paths()))
    spot, prices = history(folder, 2024, 3)
    if not np.array_equal(pd.to_datetime(spot.t, unit="ms", utc=True), HOURS):
        raise ValueError("Unexpected ETH timestamps")
    if not np.isfinite(prices.fund).all():
        raise ValueError("Missing settlement mark")
    for frame in (spot[["o","h","l","c"]], prices[["open","high","low","close"]]):
        if not (np.isfinite(frame) & frame.gt(0)).all().all():
            raise ValueError("Unusable price data")
    event = signal(spot, prices, oi)
    results = replay(spot, prices, {STUDY:event}, {STUDY:6}, trials)
    decision = verdict([results], STUDY)
    if results["rules"][STUDY]["spot"]["max_closes_30d"] < 20:
        decision["spot"] = "reject"
    return {**output, "status": "development", "trials": trials, "screen": decision, **results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
