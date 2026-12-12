"""Development replay. Pass a directory of checksum-verified Binance monthly ZIPs.
Names are {spot,klines,markPriceKlines,fundingRate}-YYYY-MM.zip for ETHUSDT.
Use 1h spot bars and USD-M price and mark bars, plus settlement rates.
Run with PYTHONPATH=worker. Only the registered historical periods are read.
"""
import json
from pathlib import Path
import sys

import pandas as pd
import numpy as np

from ethlab.config import Rules
from ethlab.research import STUDIES, BASE, HOUR, causal, run
from paired_shock_absorption_2024 import simulate

PERIODS = [(2023, 12), (2024, 12), (2025, 9)]


def history(root, year, months):
    def read(kind):
        return pd.concat([
            pd.read_csv(root / f"{kind}-{year}-{m:02}.zip", header=None if kind == 'spot' else 0)
            for m in range(1, months + 1)
        ], ignore_index=True)

    spot = read("spot")[[0, 1, 2, 3, 4, 5, 7, 8]].set_axis(["t","o","h","l","c","v","q","n"], axis=1)
    if spot.t.iloc[0] > 10**14:
        spot.t = spot.t // 1000
    prices = read("klines")
    marks = read("markPriceKlines")
    daily = root / "markPriceKlines-2026-06-29.zip"
    if year == 2026 and months >= 6 and daily.exists():
        missing_day = pd.read_csv(daily)
        if not missing_day.open_time.isin(marks.open_time).any():
            marks = pd.concat([marks, missing_day]).sort_values("open_time").reset_index(drop=True)
    rates = read("fundingRate")
    start = pd.Timestamp(year=year, month=1, day=1, tz='UTC')
    end = start + pd.DateOffset(months=months)
    times = np.arange(start.value // 10**6, end.value // 10**6, HOUR)
    for actual in (spot.t, prices.open_time, marks.open_time):
        if not np.array_equal(actual, times):
            raise ValueError("Missing or duplicate hourly bars")
    if not (rates.funding_interval_hours == 8).all() or not np.array_equal(
            rates.calc_time // HOUR, times[::8] // HOUR) or (rates.calc_time % HOUR >= 60000).any():
        raise ValueError("Funding coverage")
    prices["fund"] = 0.
    prices.loc[::8, "fund"] = marks.open.values[::8] * rates.last_funding_rate.values
    prices["vol"] = prices.close.pct_change().rolling(24).std().fillna(0)
    return spot, prices


def replay(root, year, months):
    spot, prices = history(root, year, months)
    quarters = pd.to_datetime(spot.t, unit="ms", utc=True).dt.quarter
    for spec in (*BASE[:2], *STUDIES[2:8]):
        benchmark = spec in BASE[:2]
        stats, _, _ = run(spot, spec, int(spot.t.iloc[0]), int(spot.t.iloc[-1]) + HOUR, Rules(), benchmark)
        record = dict(year=year, version=spec.id, spot={k:stats[k] for k in
                      ("net_return","drawdown","closes","win_rate","fees")})
        if not benchmark:
            signals = causal(spot, spec)
            for label, side in (("long", 1), ("short", -1)):
                result = simulate(prices, signals, side)
                result["quarters"] = [simulate(prices[quarters==q], signals[quarters==q], side)
                                      for q in sorted(quarters.unique())]
                record[label] = result
        print(json.dumps(record, allow_nan=False), flush=True)


if __name__ == '__main__':
    for year, months in PERIODS:
        try:
            replay(Path(sys.argv[1]), year, months)
        except (ValueError, FileNotFoundError) as error:
            print(json.dumps(dict(year=year, invalid=str(error))))
