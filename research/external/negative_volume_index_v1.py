"""Pre-registered Q1 study. Requires the named external reservation."""
import argparse
import json
from pathlib import Path

import numpy as np

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


NAME = "negative-volume-index-v1"


def signal(spot):
    if not spot.t.diff().iloc[1:].eq(3_600_000).all():
        raise ValueError("Expected complete hourly timeline")
    if not (np.isfinite(spot[["c", "v"]]).all().all() and spot[["c", "v"]].gt(0).all().all()):
        raise ValueError("Invalid spot price or volume")
    step = spot.c.div(spot.c.shift()).where(spot.v.lt(spot.v.shift()), 1.)
    index = 1000 * step.cumprod()
    trend = index.ewm(span=255, adjust=False, min_periods=255).mean()
    return index.shift().le(trend.shift()) & index.gt(trend)


def study(folder, trials):
    if trials < 52466:
        raise ValueError("Use latest post-reservation multiplicity")
    archives = collect(folder, price_paths())
    spot, prices = inputs(folder)
    return dict(study=NAME, archives=archives, **screen(spot, prices, NAME, signal(spot), trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
