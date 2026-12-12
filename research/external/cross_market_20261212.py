"""Development-only ETH/BTC screens. No live orders or access to control periods.
Reuse the monthly inputs for combinations_20261212, plus btc-YYYY-MM.zip
from Binance BTCUSDT spot klines, 1h. Require matching hourly timestamps.
"""
from dataclasses import replace
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

from combinations_20261212 import history
from ethlab.config import Rules
from ethlab.execution import simulate as spot_sim
from ethlab.research import STUDIES, BASE, causal, stable_seed, bootstrap
from ethlab.strategy import Spec
from paired_shock_absorption_2024 import simulate as perp_sim


def signals(spot, btc):
    change = btc.pct_change(6, fill_method=None)
    lag = change - spot.c.pct_change(6, fill_method=None)
    catchup = (change > .02) & (lag >= .01)
    ratio = spot.c / btc
    leadership = (ratio > ratio.shift().rolling(120).max()) & (btc > btc.rolling(120).mean())
    return {"btc_catchup": catchup.rolling(12, min_periods=1).max(),
            "eth_leader": leadership.rolling(48, min_periods=1).max()}


def year_replay(root, year, months):
    try:
        spot, prices = history(root, year, months)
    except ValueError as error:
        print(json.dumps(dict(year=year, invalid_perp=str(error))))
        prices = None
        frames = [pd.read_csv(root/f"spot-{year}-{m:02}.zip", header=None)
                  for m in range(1, months+1)]
        spot = pd.concat(frames, ignore_index=True)[[0,1,2,3,4,5,7]].set_axis(["t","o","h","l","c","v","q"],axis=1)
        if spot.t.iloc[0] > 10**14:
            spot.t = spot.t // 1000
        start = pd.Timestamp(year=year, month=1, day=1, tz="UTC")
        end = start + pd.DateOffset(months=months)
        if not np.array_equal(spot.t, np.arange(start.value//10**6, end.value//10**6, 3600000)):
            raise ValueError("Invalid spot data")
    btc = pd.concat([pd.read_csv(root/f"btc-{year}-{m:02}.zip", header=None)
                     for m in range(1, months+1)], ignore_index=True)
    timestamp = btc[0] // 1000 if btc[0].iat[0] > 10**14 else btc[0]
    if not np.array_equal(timestamp, spot.t) or not (btc[4] > 0).all():
        raise ValueError("Invalid BTC source")
    rules = Rules()
    stress = replace(rules, spread_bps=2*rules.spread_bps, slippage_bps=2*rules.slippage_bps,
                     taker_bps=1.5*rules.taker_bps, maker_bps=1.5*rules.maker_bps)
    periods = pd.to_datetime(spot.t, unit="ms", utc=True).dt.quarter
    cross = signals(spot, btc[4])
    # Spot simulation consumes the supplied series and only uses spec.order.
    cases = [(name, signal, Spec("hold")) for name, signal in cross.items()]
    cases.extend((s.id, causal(spot, s), s) for s in (*BASE[:2], *STUDIES[2:8]))
    for name, signal, spec in cases:
        benchmark = name in (BASE[0].id, BASE[1].id)
        base, _, fills = spot_sim(spot, signal, spec, rules, benchmark=benchmark)
        high_cost, _, _ = spot_sim(spot, signal, spec, stress, benchmark=benchmark)
        record = dict(year=year, name=name, closed=base["closes"], net=base["net_return"],
                      wins=sum((f.get("pnl") or 0) > 0 for f in fills), dd=base["drawdown"],
                      stressed=high_cost["net_return"])
        if not benchmark:
            # Conservative diagnostic floor only. The worker freezes the full count.
            risk = bootstrap(base["daily_returns"], stable_seed(name), multiplicity=45328)
            record.update(lower=risk["lower_return"], status=risk["p_status"])
        if name in cross and prices is not None:
            for label, side in (("long", 1), ("short", -1)):
                result = perp_sim(prices, signal, side)
                result["quarters"] = [perp_sim(prices[periods==q],signal[periods==q],side)
                                      for q in sorted(periods.unique())]
                record[label] = result
        print(json.dumps(record, allow_nan=False))


if __name__ == "__main__":
    for year, months in [(2024, 12), (2025, 9), (2026, 8)]:
        year_replay(Path(sys.argv[1]), year, months)
