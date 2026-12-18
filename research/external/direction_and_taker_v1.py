"""Q1 development screens. Each rule requires its own prior Railway reservation."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen

FLOORS = {"direction-event-v1": 52189, "taker-price-split-v1": 52192}


def direction_event(spot):
    hits = np.zeros(len(spot), dtype=bool)
    extreme = None
    seeking_up = True
    for i, (close, volume) in enumerate(zip(spot.c, spot.v)):
        if volume <= 0:
            extreme = None
            seeking_up = True
        elif extreme is None:
            extreme = close
        elif seeking_up:
            extreme = min(extreme, close)
            if close >= extreme * 1.01:
                hits[i] = True
                extreme = close
                seeking_up = False
        else:
            extreme = max(extreme, close)
            if close <= extreme * .99:
                extreme = close
                seeking_up = True
    return pd.Series(hits, index=spot.index)


def side_prices(base, quote, buy_base, buy_quote):
    sell_base, sell_quote = base - buy_base, quote - buy_quote
    for series in (buy_base, buy_quote, sell_base, sell_quote):
        if not np.isfinite(series).all() or series.lt(0).any():
            raise ValueError("Invalid taker volumes")

    def weighted_price(quantity, turnover):
        valid = quantity.gt(0) & turnover.gt(0)
        return turnover.where(valid).rolling(3).sum() / quantity.where(valid).rolling(3).sum()

    return weighted_price(buy_base, buy_quote), weighted_price(sell_base, sell_quote)


def taker_price_split(spot, prices, takers):
    if not (spot.t.equals(takers.t) and spot.t.equals(prices.open_time)):
        raise ValueError("Taker timestamps differ")
    buy, sell = side_prices(spot.v, spot.q, takers.buy_base, takers.buy_quote)
    contract_buy, contract_sell = side_prices(prices.volume, prices.quote_volume,
                                             prices.taker_buy_volume, prices.taker_buy_quote_volume)
    return buy.ge(1.001 * sell) & contract_buy.lt(contract_sell)


def study(name, folder, trials):
    if trials < FLOORS[name]:
        raise ValueError("Use the current post-reservation multiplicity")
    hashes = collect(folder, price_paths())
    spot, prices = inputs(folder)
    if name == "direction-event-v1":
        event = direction_event(spot)
    else:
        takers = pd.concat([
            pd.read_csv(folder / f"spot-2024-{month:02}.zip", header=None, usecols=[0, 9, 10])
            for month in range(1, 4)
        ], ignore_index=True).set_axis(["t", "buy_base", "buy_quote"], axis=1)
        event = taker_price_split(spot, prices, takers)
    return dict(study=name, archives=hashes, **screen(spot, prices, name, event, trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("study", choices=FLOORS)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(study(args.study, args.directory, args.trials), allow_nan=False, indent=2))
