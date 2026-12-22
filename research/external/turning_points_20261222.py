"""Reserved Q1 2024 development studies. Select one registered study per run."""
import argparse
import json
from pathlib import Path

import numpy as np

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


def gravity_turn(spot, contract):
    midpoint = (spot.h + spot.l) / 2
    weights = np.arange(10, 0, -1)
    gravity = -midpoint.rolling(10).apply(lambda window: window @ weights / window.sum(), raw=True)
    change = gravity.diff()
    return change.gt(0) & change.shift().le(0)


def reversal_gap(spot, contract):
    cash = np.sign(spot.c.diff())
    perp = np.sign(contract.close.diff())
    def flips(direction):
        valid = direction.abs().eq(1).rolling(7).sum().eq(7)
        return (direction * direction.shift()).lt(0).rolling(6).sum().where(valid)
    disordered = flips(cash).ge(4) & flips(perp).le(1)
    return disordered.shift(1, fill_value=False) & cash.eq(1) & perp.eq(1) & contract.close.shift().gt(contract.close.shift(7))


STUDIES = {"gravity-turn-v1": gravity_turn, "reversal-gap-v1": reversal_gap}


def study(name, folder, trials):
    if trials < 52562:
        raise ValueError("Use the combined post-reservation trial count")
    archives = collect(folder, price_paths())
    spot, contract = inputs(folder)
    if not spot.t.equals(contract.open_time) or not spot.t.diff().iloc[1:].eq(3600000).all():
        raise ValueError("Expected continuous synchronized hourly bars")
    if not (spot.v.gt(0).all() and contract.volume.gt(0).all()):
        raise ValueError("Incomplete trading volume")
    return dict(study=name, archives=archives,
                **screen(spot, contract, name, STUDIES[name](spot, contract), trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=STUDIES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.name, args.directory, args.trials), allow_nan=False, indent=2))
