"""Frozen ETH trading-hour mechanisms. Run as inventory_v1.py with the same ZIPs."""
import json
from pathlib import Path
import sys

import numpy as np

from inventory_v1 import screen_batch, TRIAL_FLOOR

HOURS = {"elastic_side": 10, "quiet_handoff": 8, "jump_partition": 12, "flow_rotation": 8}


def events(spot, futures):
    change = np.log(spot.c / spot.o)
    width = np.log(spot.h / spot.l)

    def response(direction):
        move = change.abs().where(direction, 0.).shift().rolling(12).sum()
        turnover = spot.q.where(direction, 0.).shift().rolling(12).sum()
        enough = direction.shift().rolling(12).sum() >= 3
        return move / turnover.where(enough)

    elastic = (
        (response(change > 0) > 2 * response(change < 0))
        & (change < 0) & (spot.q > spot.q.shift().rolling(24).median())
    )
    handoff = (
        (spot.t // 3600000 % 8 == 0)
        & (width.shift() > width.shift(2).rolling(72).median())
        & (width < width.shift())
        & (spot.c > (spot.h.shift() + spot.l.shift()) / 2)
    )
    # Strict majority of squared returns implies a unique largest absolute bar.
    largest = change.abs().rolling(24).max()
    recent_drop = change.shift(2).rolling(7).min()
    jump = (
        (recent_drop == -largest)
        & (2 * largest.pow(2) > change.pow(2).rolling(24).sum())
        & (change.rolling(24).sum() > recent_drop)
    )
    share = spot.buy / spot.v
    imbalance = (2 * share - 1).abs()
    level = imbalance.shift(2).rolling(72).quantile(.75)
    rotation = (
        (imbalance.shift() > level) & (imbalance > level)
        & (share.shift() < .5) & (share > .5)
    )
    return {"elastic_side": elastic, "quiet_handoff": handoff,
            "jump_partition": jump, "flow_rotation": rotation}


if __name__ == "__main__":
    result = screen_batch(Path(sys.argv[1]), "short-horizon-v1", events, HOURS,
                          TRIAL_FLOOR + 3 * len(HOURS), min_activity=20)
    print(json.dumps(result, allow_nan=False, indent=2))
