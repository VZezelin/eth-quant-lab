"""Pre-registered Q1 study. Requires the named external reservation."""
import argparse
import json
from pathlib import Path

import numpy as np

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


NAME = "jump-share-v1"


def signal(spot):
    if not spot.t.diff().iloc[1:].eq(3_600_000).all():
        raise ValueError("Expected complete hourly timeline")
    returns = np.log(spot.c.where(spot.v.gt(0))).diff()
    magnitude = returns.abs()
    realized = returns.pow(2).rolling(24).sum()
    bipower = (np.pi / 2) * (24 / 23) * (magnitude * magnitude.shift()).rolling(23).sum()
    jump_share = (1 - bipower / realized.where(realized.gt(0))).clip(lower=0)
    prior_max = magnitude.shift().rolling(23).max()
    return returns.lt(0) & magnitude.gt(prior_max) & jump_share.ge(0.5)


def study(folder, trials):
    if trials < 52376:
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
