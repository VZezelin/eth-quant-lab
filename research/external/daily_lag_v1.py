"""Q1 preregistered ETH daily interval continuation. Requires a ledger reservation."""
import argparse
import json
from pathlib import Path

import pandas as pd

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen

STUDY = "daily-lag-v1"


def signal(spot):
    # Index i labels the hour that ends at E-1h. Latest historical end = i-16.
    block = (spot.o / spot.o.shift(6) - 1).where(spot.v.rolling(7).min() > 0)
    samples = pd.concat([block.shift(24*d - 8) for d in range(1, 11)], axis=1)
    scheduled = (spot.t // 3600000 + 2) % 6 == 0
    return scheduled & (samples.median(axis=1, skipna=False) > .0033)


def study(folder, trials):
    if trials < 51714:
        raise ValueError("Use post-reservation combined trial count")
    hashes = collect(folder, price_paths())
    spot, prices = inputs(folder)
    return dict(study=STUDY, archives=hashes, **screen(spot, prices, STUDY, signal(spot), trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
