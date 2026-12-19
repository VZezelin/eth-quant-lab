"""Pre-registered Q1 study. Requires the named external reservation."""
import argparse
import json
from pathlib import Path

import numpy as np

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


NAME = "range-liquidity-v1"


def spread_proxy(high, low, volume):
    high, low = high.where(volume.gt(0)), low.where(volume.gt(0))
    log_range = np.log(high / low)
    combined = np.log(high.rolling(2).max() / low.rolling(2).min())
    alpha = (np.hypot(log_range, log_range.shift()) - combined) / (np.sqrt(2) - 1)
    return 2 * np.tanh(alpha.clip(lower=0) / 2)


def signal(spot, contract):
    if (not spot.t.equals(contract.open_time)
            or not spot.t.diff().iloc[1:].eq(3_600_000).all()):
        raise ValueError("Expected synchronized hourly bars")
    cash = spread_proxy(spot.h, spot.l, spot.v)
    perp = spread_proxy(contract.high, contract.low, contract.volume)
    cash_median = cash.shift().rolling(24).median()
    perp_median = perp.shift().rolling(24).median()
    return (cash.shift().gt(cash_median.shift()) & cash.le(cash_median)
            & perp.gt(perp_median) & spot.c.lt(spot.c.shift()))


def study(folder, trials):
    if trials < 52283:
        raise ValueError("Use latest post-reservation multiplicity")
    archives = collect(folder, price_paths())
    spot, prices = inputs(folder)
    return dict(study=NAME, archives=archives, **screen(spot, prices, NAME, signal(spot, prices), trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
