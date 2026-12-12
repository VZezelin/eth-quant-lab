"""Development only. PYTHONPATH=worker, checksum-verified ETHUSDT Q1 2024 archives."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import numpy as np
from combinations_20261212 import history
from paired_shock_absorption_2024 import simulate as perpetual
from ethlab.config import Rules
from ethlab.execution import simulate
from ethlab.research import BASE, causal


def targets(frame):
    high_age = frame.h.rolling(26).apply(lambda x: np.argmax(x[::-1]), raw=True)
    low_age = frame.l.rolling(26).apply(lambda x: np.argmin(x[::-1]), raw=True)
    oscillator = 4 * (low_age - high_age)
    trigger = (oscillator > 50) & (oscillator.shift() <= 50)
    return trigger.rolling(12, min_periods=1).max()


def replay(folder):
    spot, prices = history(folder, 2024, 3)
    signal = targets(spot)
    rules = Rules()
    stress = replace(rules, spread_bps=2*rules.spread_bps, slippage_bps=2*rules.slippage_bps,
                     taker_bps=1.5*rules.taker_bps, maker_bps=1.5*rules.maker_bps)
    output = {}
    for label, spec, target, limits, benchmark in (
        ('spot', BASE[1], signal, rules, False), ('stress', BASE[1], signal, stress, False),
        *((s.family, s, causal(spot, s), rules, True) for s in BASE[:2]),
    ):
        metrics, _, _ = simulate(spot, target, spec, limits, benchmark=benchmark)
        output[label] = {k: metrics[k] for k in ('closes','net_return','fees','drawdown')}
    for label, side in [('perp_long', 1), ('perp_short', -1)]:
        output[label] = perpetual(prices, signal, side)
    return output


if __name__ == '__main__':
    print(json.dumps(replay(Path(sys.argv[1])), indent=2, allow_nan=False))
