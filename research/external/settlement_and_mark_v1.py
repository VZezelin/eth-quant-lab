"""Two preregistered Q1 development screens. Run after the worker reserves the named study."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen

FLOORS = {"settlement-crowding-v1": 51893, "mark-excursion-v1": 51896}
HOUR = 3600000


def settlement_event(times, rates):
    events = rates.calc_time // HOUR * HOUR
    scheduled = times[times % (8 * HOUR) == 0]
    if (not np.array_equal(events, scheduled) or not np.isfinite(rates.last_funding_rate).all()
            or not rates.funding_interval_hours.eq(8).all()
            or not (rates.calc_time - events).between(0, 59999).all()):
        raise ValueError("Missing or invalid scheduled rate")
    values = rates.last_funding_rate
    threshold = values.shift().rolling(21).quantile(.75)
    return times.isin(events[values.gt(0) & values.gt(threshold)])


def mark_event(spot, prices, marks):
    columns = ["open", "high", "low", "close"]
    if (not np.array_equal(marks.open_time, prices.open_time)
            or not np.isfinite(marks[columns]).all().all() or marks.low.le(0).any()
            or (marks.low > marks[["open","close"]].min(axis=1)).any()
            or (marks.high < marks[["open","close"]].max(axis=1)).any()):
        raise ValueError("Invalid synchronized mark OHLC")
    floor = marks.low.shift().rolling(24).min()
    return (prices.low.lt(floor) & marks.low.ge(floor) & prices.close.gt(floor)
            & spot.v.gt(0) & prices.volume.gt(0))


def study(name, folder, trials):
    if trials < FLOORS[name]:
        raise ValueError("Use current post-reservation multiplicity")
    hashes = collect(folder, price_paths())
    spot, prices = inputs(folder)
    archive = "fundingRate" if name == "settlement-crowding-v1" else "markPriceKlines"
    rows = pd.concat([pd.read_csv(folder / f"{archive}-2024-{month:02}.zip")
                      for month in range(1,4)], ignore_index=True)
    event = settlement_event(spot.t, rows) if archive == "fundingRate" else mark_event(spot, prices, rows)
    return dict(study=name, archives=hashes, **screen(spot, prices, name, event, trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("study", choices=FLOORS)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(study(args.study, args.directory, args.trials), allow_nan=False, indent=2))
