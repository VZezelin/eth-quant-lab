"""Development-only execution sensitivity for frozen hourly events.

PYTHONPATH=worker python research/external/forward_20261212.py ARCHIVE_DIRECTORY
Use the verified monthly ZIPs required by combinations_20261212.py plus
minute-YYYY-MM.zip (ETHUSDT 1m spot bars) and the missing daily mark archive.
"""
from collections import deque
from dataclasses import replace
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from combinations_20261212 import history
from paired_shock_absorption_2024 import simulate as perp_screen
from ethlab.config import Rules, MINUTE, DAY, SEED_CASH
from ethlab.execution import Account, fill, plan
from ethlab.research import BASE, FLOW_STUDIES, SHORT_STUDIES, HOUR, causal, run, bootstrap, stable_seed

PERIODS = ((2024, 12), (2025, 9), (2026, 8))
PROBES = tuple(s for s in FLOW_STUDIES if s.family in ("thin_retest", "wick_transfer"))


def minute_history(root, year, months, spot):
    pieces = [pd.read_csv(root/f"minute-{year}-{m:02}.zip", header=None, usecols=[0,1,4,5])
              for m in range(1,months+1)]
    bars = pd.concat(pieces, ignore_index=True).set_axis(["t","o","c","v"],axis=1)
    if bars.t.iloc[0] > 10**14:
        bars.t = bars.t // 1000
    expected = np.arange(spot.t.iat[0], spot.t.iat[-1]+HOUR, MINUTE)
    if not np.array_equal(bars.t, expected):
        raise ValueError("Missing or duplicate minute")
    if not np.array_equal(bars.c.to_numpy()[59::60], spot.c.to_numpy()):
        raise ValueError("Hourly and minute close mismatch")
    if not np.isfinite(bars.to_numpy()).all() or (bars.v < 0).any() or (bars[["o","c"]] <= 0).any().any():
        raise ValueError("Invalid minute data")
    return bars


def minute_screen(bars, signal, volatility, spec, rules, benchmark=False):
    account = Account()
    targets = np.asarray(signal, dtype=float)
    recent = deque()
    closed = wins = maximum = 0
    fees = worst = 0.
    preceding_volume = vol = target = 0.
    forced = {}
    for i, (t, opening, close, volume) in enumerate(bars.itertuples(index=False, name=None)):
        pending = account.pending
        if pending and t >= pending["t"] + rules.latency_ms:
            spread = opening * rules.spread_bps / 20000
            trade = fill(account, pending, t, opening-spread, opening+spread, preceding_volume, rules)
            account.pending = None
            if trade:
                fees += trade["fee"]
                if trade["reason"] != "strategy allocation":
                    forced[trade["reason"]] = forced.get(trade["reason"], 0) + 1
                if trade["pnl"] is not None:
                    closed += 1
                    wins += int(trade["pnl"] > 0)
                    recent.append(t)
                    while recent[0] <= t - 30*DAY:
                        recent.popleft()
                    maximum = max(maximum, len(recent))
        preceding_volume = volume
        boundary = i % 60 == 59
        if boundary:
            target = targets[i//60]
            vol = volatility[i//60]
        at = t + MINUTE - 1
        if benchmark:
            goal, reason = target, "strategy allocation"
        else:
            goal, reason = account.risk(at, close, vol, rules, target)
        forced_exit = reason != "strategy allocation"
        if forced_exit and account.pending and account.pending["reason"] == "strategy allocation":
            account.pending = None
        if (boundary or forced_exit) and account.pending is None:
            account.pending = plan(account, goal, close, at, spec, reason, rules)
        equity = account.equity(close)
        account.peak = max(account.peak, equity)
        worst = max(worst, 1-equity/account.peak)
    return dict(net=equity/SEED_CASH-1, dd=worst, fees=fees, closed=closed, wins=wins,
                max_closes_30d=maximum, forced=forced, marked_eth=account.qty)


def replay(root, year, months):
    bars, prices = history(root, year, months)
    minutes = minute_history(root, year, months, bars)
    rules = Rules()
    stressed = replace(rules, spread_bps=rules.spread_bps*2, slippage_bps=rules.slippage_bps*2,
                       taker_bps=rules.taker_bps*1.5, maker_bps=rules.maker_bps*1.5)
    volatility = bars.c.pct_change().rolling(24, min_periods=8).std().fillna(0).to_numpy()
    quarters = pd.to_datetime(bars.t,unit="ms",utc=True).dt.quarter
    for spec in (*BASE[:2], *PROBES, *SHORT_STUDIES):
        benchmark = spec in BASE
        signal = causal(bars, spec)
        args = bars, spec, int(bars.t.iat[0]), int(bars.t.iat[-1])+HOUR
        base = run(*args, rules, bench=benchmark)[0]
        record = dict(year=year, months=months, version=spec.id, net=base["net_return"],
                      dd=base["drawdown"], closed=base["closes"],
                      minute=minute_screen(minutes, signal, volatility, spec, rules, benchmark))
        if not benchmark:
            record["stress"] = run(*args, stressed)[0]["net_return"]
            record["minute_stress"] = minute_screen(minutes, signal, volatility, spec, stressed)
            mc = bootstrap(base["daily_returns"], stable_seed(spec.id), multiplicity=47424)
            record["p_status"] = mc["p_status"]
            record["lower"] = mc["lower_return"]
        if spec in SHORT_STUDIES:
            for label, side in (("long", 1), ("short", -1)):
                result = perp_screen(prices, signal, side)
                result["quarters"] = [perp_screen(prices[quarters==q], signal[quarters==q], side)
                                      for q in sorted(quarters.unique())]
                record[label] = result
        print(json.dumps(record, allow_nan=False), flush=True)


if __name__ == "__main__":
    for year, months in PERIODS:
        replay(Path(sys.argv[1]), year, months)
