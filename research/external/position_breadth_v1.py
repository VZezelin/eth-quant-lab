"""ETH public USD-M position/account breadth. Without --trials, audit only."""
import argparse
import json
from pathlib import Path

import pandas as pd

from oi_participation_v1 import DATES, collect, price_paths, align_oi
from q1_execution import inputs, screen

STUDY = "position-breadth-v1"
FIELDS = ["sum_toptrader_long_short_ratio", "count_toptrader_long_short_ratio"]


def signal(position, count):
    usable = position.notna() & count.notna()
    return (usable.rolling(7).sum().eq(7)
            & (position > position.shift(6)) & (count < count.shift(6)))


def study(folder, trials=None):
    dates = DATES.strftime("%Y-%m-%d")
    hashes = collect(folder, [(f"oi-{day}", f"futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-{day}.zip")
                              for day in dates])
    audit = json.loads(Path(__file__).with_name("oi_participation_v1_audit.json").read_text())
    if hashes != audit["archives"]:
        raise ValueError("Q1 metrics changed since audit")
    rows = pd.concat([pd.read_csv(folder / f"oi-{day}.zip", usecols=["create_time", "symbol", *FIELDS])
                      for day in dates], ignore_index=True)
    position, count = [align_oi(rows.rename(columns={k: "sum_open_interest"})) for k in FIELDS]
    usable = position.notna() & count.notna()
    result = dict(study=STUDY, usable=int(usable.sum()), expected=len(usable),
                  metrics_hashes="oi_participation_v1_audit.json")
    if usable.mean() < .99:
        return dict(result, status="insufficient_coverage")
    if trials is None:
        return dict(result, status="inputs_ready")
    if trials < 51717:
        raise ValueError("Use post-reservation combined trial count")
    result["archives"] = collect(folder, price_paths())
    spot, prices = inputs(folder)
    return dict(result, **screen(spot, prices, STUDY, signal(position, count), trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
