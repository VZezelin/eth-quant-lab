"""Replay registered events in development only. See flow_20261212.md and combinations_20261212.py."""
import json
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

from combinations_20261212 import history
from paired_shock_absorption_2024 import simulate
from ethlab.config import Rules
from ethlab.research import BASE, FLOW_STUDIES, HOUR, bootstrap, causal, run, stable_seed


def compare(root, year, months):
    spot, prices = history(root, year, months)
    if not (spot[["n", "q", "v"]] > 0).all().all():
        raise ValueError("Unusable turnover data")
    quarters = pd.to_datetime(spot.t, unit="ms", utc=True).dt.quarter
    start, end = int(spot.t.iloc[0]), int(spot.t.iloc[-1]) + HOUR
    rules = Rules()
    stress = replace(rules, spread_bps=2*rules.spread_bps, slippage_bps=2*rules.slippage_bps,
                     maker_bps=1.5*rules.maker_bps, taker_bps=1.5*rules.taker_bps)
    for spec in (*BASE[:2], *FLOW_STUDIES):
        benchmark = spec in BASE
        stats, _, fills = run(spot, spec, start, end, rules, benchmark)
        record = dict(year=year, months=months, version=spec.id,
                      net=stats["net_return"], dd=stats["drawdown"], closed=stats["closes"],
                      wins=sum((fill.get("pnl") or 0)>0 for fill in fills),
                      fees=stats["fees"])
        if not benchmark:
            high_cost, _, _ = run(spot, spec, start, end, stress)
            # Diagnostic lower bound on trial count. The worker uses the full registry.
            mc = bootstrap(stats["daily_returns"], stable_seed(spec.id), multiplicity=45364)
            record.update(stress=high_cost["net_return"], lower=mc["lower_return"],
                          status=mc["p_status"], p_adjusted_upper=min(1.,mc["p"]*45364))
            signal = causal(spot, spec)
            for label, side in (("long",1), ("short",-1)):
                result = simulate(prices, signal, side)
                result["quarters"] = [simulate(prices[quarters==q], signal[quarters==q], side)
                                      for q in sorted(quarters.unique())]
                record[label] = result
        print(json.dumps(record, allow_nan=False), flush=True)


if __name__ == "__main__":
    for year, months in [(2024,12), (2025,9), (2026,8)]:
        compare(Path(sys.argv[1]), year, months)
