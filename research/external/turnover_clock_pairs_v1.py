"""Run only under the turnover-clock-pairs-v1 four-slot reservation."""
import argparse
import json
from pathlib import Path

from ethlab.strategy import turnover_event
from oi_participation_v1 import collect, price_paths
from q1_execution import inputs, screen


def study(folder, trials):
    if trials < 52388:
        raise ValueError("Use post-reservation combined trials")
    hashes = collect(folder, price_paths())
    spot, prices = inputs(folder)
    results = {}
    for name in ("impact_release", "volume_clock"):
        event = turnover_event(spot, name)
        results[name] = screen(spot, prices, name, event, trials, contracts_only=True)
    return dict(study="turnover-clock-pairs-v1", trials=trials, archives=hashes, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trials", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.trials), allow_nan=False, indent=2))
