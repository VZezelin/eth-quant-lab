"""Q1 development only. Run each study after its named worker reservation."""
import argparse
import json
from pathlib import Path

import numpy as np

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


def coppock_turn(spot):
    returns = spot.c.pct_change(11, fill_method=None) + spot.c.pct_change(14, fill_method=None)
    weights = np.arange(1, 11) / 55
    curve = returns.rolling(10).apply(lambda window: window @ weights, raw=True)
    return curve.shift(2).ge(curve.shift()) & curve.gt(curve.shift()) & curve.lt(0)


def hourly_vwap(quote, base, low, high):
    if not np.isfinite(quote).all() or quote.lt(0).any():
        raise ValueError("Invalid quote volume")
    avg = quote.div(base.where(base.gt(0) & quote.gt(0)))
    if ((avg < low - 1e-6) | (avg > high + 1e-6)).any():
        raise ValueError("Hourly VWAP outside its price range")
    return avg


def vwap_convergence(spot, prices):
    cash_vwap = hourly_vwap(spot.q, spot.v, spot.l, spot.h)
    contract_vwap = hourly_vwap(prices.quote_volume, prices.volume, prices.low, prices.high)
    return (contract_vwap.le(cash_vwap * .999)
            & prices.close.sub(spot.c).abs().le(spot.c * .0002))


FLOORS = {"coppock-turn-v1": 52175, "vwap-convergence-v1": 52178}


def study(name, folder, trials):
    if trials < FLOORS[name]:
        raise ValueError("Use current post-reservation multiplicity")
    hashes = collect(folder, price_paths())
    spot, prices = inputs(folder)
    signal = coppock_turn(spot) if name == "coppock-turn-v1" else vwap_convergence(spot, prices)
    return dict(study=name, archives=hashes, **screen(spot, prices, name, signal, trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("study", choices=FLOORS)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(study(args.study, args.directory, args.trials), allow_nan=False, indent=2))
