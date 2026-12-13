"""Causal cost hurdle. Run with the same archive directory as inventory_v1."""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from inventory_v1 import screen_batch, TRIAL_FLOOR
from short_horizon_v1 import HOURS as SHORT_HOURS

HOURS = {"net_hurdle": 6}
SAMPLES = 360


def features(spot, prices):
    def six(values):
        return values.rolling(6).sum()

    volume = six(spot.v)
    perp_volume = six(prices.volume.where(prices.volume > 0))
    ticket = six(spot.q) / six(spot.n).replace(0, np.nan)
    return np.column_stack([
        np.log(spot.c / spot.c.shift(6)),
        six(np.log(spot.c).diff().pow(2)),
        2 * six(spot.buy) / volume - 1,
        2 * six(prices.taker_buy_volume) / perp_volume - 1,
        prices.close / spot.c - 1,
        np.log(volume / perp_volume),
        np.log(ticket / ticket.shift(6)),
    ])


def predict(sample, labels, current):
    valid = np.isfinite(sample).all(axis=1) & np.isfinite(labels)
    if valid.sum() < 350 or not np.isfinite(current).all():
        return np.nan
    x = sample[valid]
    y = np.clip(labels[valid], -.05, .05)
    mean = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale == 0] = np.inf
    design = np.clip((x - mean) / scale, -3, 3)
    query = np.clip((current - mean) / scale, -3, 3)
    center = design.mean(axis=0)
    design -= center
    gram = design.T @ design + 36 * np.eye(design.shape[1])
    weights = np.linalg.solve(gram, design.T @ (y - y.mean()))
    return y.mean() + (query - center) @ weights


def forecast(spot, prices):
    rows = np.flatnonzero((spot.t // 3600000) % 6 == 5)
    x = features(spot, prices)[rows]
    opening = spot.o.to_numpy()
    predictions = np.full(len(spot), np.nan)
    for pos, i in enumerate(rows):
        # Eight bars from signal to label maturity, so the preceding
        # six-hour decision is always excluded from the fit.
        end = np.searchsorted(rows, i - 8, side="right")
        if end < SAMPLES:
            continue
        past = slice(end - SAMPLES, end)
        j = rows[past]
        y = np.log(opening[j + 8] / opening[j + 2])
        predictions[i] = predict(x[past], y, x[pos])
    return pd.Series(predictions, index=spot.index)


def events(spot, prices):
    return {"net_hurdle": forecast(spot, prices) > .0048}


if __name__ == "__main__":
    count = TRIAL_FLOOR + 3 * (len(SHORT_HOURS) + len(HOURS))
    result = screen_batch(Path(sys.argv[1]), "net-hurdle-v1", events, HOURS, count,
                          min_activity=20)
    print(json.dumps(result, allow_nan=False, indent=2))
