"""Offline development replay. PYTHONPATH=worker python research/external/inventory_v1.py DIR

Use the monthly ETHUSDT ZIPs documented by combinations_20261212.py with
a matching .sha256 file next to each ZIP. Scope is locked by inventory-v1.md.
"""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from combinations_20261212 import history
from paired_shock_absorption_2024 import simulate as perpetual
from ethlab.config import DAY, SEED_CASH, Rules
from ethlab.execution import simulate as spot_replay
from ethlab.research import BASE, bootstrap, causal, stable_seed

PERIODS = ((2024, 12), (2025, 9))
HOURS = {"cash_pressure": 24, "pinned_sellers": 30, "inventory_exit": 36, "basis_repair": 18}
# Conservative floor at registration. No admission is possible from this replay.
TRIAL_FLOOR = 51681 + 3 * len(HOURS)


def load_inputs(root, year, months, *, spot_only=False):
    if (year, months) not in PERIODS and not (spot_only and (year, months) == (2026, 8)):
        raise ValueError("Outside registered development periods")
    hashes = {}
    kinds = ("spot", "klines") if spot_only else ("spot", "klines", "markPriceKlines", "fundingRate")
    for month in range(1, months+1):
        for kind in kinds:
            path = root / f"{kind}-{year}-{month:02}.zip"
            digest = sha256(path.read_bytes()).hexdigest()
            if digest != path.with_suffix(".sha256").read_text().split()[0]:
                raise ValueError(f"Checksum mismatch: {path.name}")
            hashes[path.name] = digest
    raw = pd.concat([pd.read_csv(root / f"spot-{year}-{m:02}.zip", header=None)
                     for m in range(1, months+1)], ignore_index=True)
    if spot_only:
        spot = raw[[0,1,2,3,4,5,7,8]].set_axis(["t","o","h","l","c","v","q","n"], axis=1)
        if spot.t.iat[0] > 10**14:
            spot.t = spot.t // 1000
        futures = pd.concat([pd.read_csv(root / f"klines-{year}-{m:02}.zip")
                             for m in range(1, months+1)], ignore_index=True)
        start = pd.Timestamp(year=year, month=1, day=1, tz="UTC")
        end = start + pd.DateOffset(months=months)
        expected = np.arange(start.value//10**6, end.value//10**6, 3600000)
        if not all(np.array_equal(t, expected) for t in (spot.t, futures.open_time)):
            raise ValueError("Missing or duplicate signal hour")
    else:
        spot, futures = history(root, year, months)
    spot["buy"] = raw[9]
    for buy, total in [(spot.buy, spot.v), (futures.taker_buy_volume, futures.volume)]:
        if not (total.ge(0) & buy.between(0, total)).all():
            raise ValueError("Invalid flow coverage")
    # A reported zero-trade hour is a closed market, never impute turnover.
    empty = futures.volume.eq(0)
    if (spot.v <= 0).any() or not (futures.loc[empty, "count"] == 0).all():
        raise ValueError("Volume and count disagree")
    if not futures.loc[empty, ["open", "high", "low", "close"]].nunique(axis=1).eq(1).all():
        raise ValueError("Inconsistent zero-trade hour")
    for frame in (spot[["o", "h", "l", "c", "q"]], futures[["open", "high", "low", "close"]]):
        if not (np.isfinite(frame) & frame.gt(0)).all().all():
            raise ValueError("Invalid input prices")
    if not spot_only and not np.isfinite(futures.fund).all():
        raise ValueError("Missing settlement")
    return spot, futures, hashes


def inventory_exit(spot):
    # Row i sees the 48 observations ending immediately before i.
    trigger = pd.Series(False, index=spot.index)
    if len(spot) <= 48:
        return trigger
    sell = spot.q.where(spot.c < spot.o, -np.inf).to_numpy()
    previous = np.lib.stride_tricks.sliding_window_view(sell[:-1], 48)
    age = np.argmax(previous[:, ::-1], axis=1) + 1
    bars = np.arange(48, len(spot))
    anchor = bars - age
    turnover = spot.q.cumsum().to_numpy()
    close = spot.c.to_numpy()
    level = spot.h.to_numpy()[anchor]
    trigger.iloc[48:] = (
        np.isfinite(sell[anchor]) & (age >= 6)
        & (close[bars-1] <= level) & (close[bars] > level)
        & (turnover[bars] - turnover[anchor] >= 4 * sell[anchor])
    )
    return trigger


def events(spot, futures):
    def share(buy, volume, n):
        return buy.rolling(n).sum() / volume.rolling(n).sum()

    cash_pressure = (
        (share(spot.buy, spot.v, 4) >= .54)
        & (share(futures.taker_buy_volume, futures.volume.where(futures.volume > 0), 4) <= .49)
        & (spot.c > spot.c.shift(4))
    )
    flow = share(spot.buy, spot.v, 3)
    pinned = (
        (flow.shift(3) <= .44) & (spot.c.shift(3) >= spot.o.shift(5))
        & (flow > .5) & (spot.c > spot.h.shift(3).rolling(3).max())
    )
    basis = futures.close.where(futures.volume > 0) / spot.c - 1
    prior = basis.shift(2).rolling(120)
    mean = prior.mean()
    repair = (
        (basis.shift() < mean - 2 * prior.std())
        & (basis >= mean) & (spot.c < spot.c.shift(3))
    )
    return {"cash_pressure": cash_pressure, "pinned_sellers": pinned,
            "inventory_exit": inventory_exit(spot), "basis_repair": repair}


def paired(prices, target, side):
    if not __debug__:
        raise RuntimeError("The perpetual simulator requires active liquidity assertions")
    active = target.shift(2, fill_value=0).astype(bool)
    active.iloc[-1] = False
    fills = active.ne(active.shift(1, fill_value=False))
    if (fills & prices.volume.eq(0)).any():
        return {"rejected": "no liquidity at scheduled fill"}
    try:
        return perpetual(prices, target, side)
    except AssertionError:
        return {"rejected": "volatility or liquidity guard"}


def spot_stats(spot, target, spec, rules, benchmark=False, *, audit=False):
    result, marks, fills = spot_replay(spot, target, spec, rules, benchmark=benchmark)
    compact = {k:result[k] for k in ("net_return", "drawdown", "closes", "fees")}
    # Reconcile the cost of the exact fills against contemporaneous raw opens.
    opening = dict(zip(spot.t, spot.o))
    crossing = sum((f["price"] - opening[f["t"]]) * f["qty"] *
                   (1 if f["side"]=="buy" else -1) for f in fills)
    compact["execution_cost_usdt"] = float(crossing + result["fees"])
    compact["gross_same_fills"] = result["net_return"] + compact["execution_cost_usdt"] / SEED_CASH
    remaining = sum(f["qty"] * (1 if f["side"]=="buy" else -1) for f in fills)
    closed = np.array([f["t"] for f in fills if f["pnl"] is not None])
    starts = np.searchsorted(closed, closed - 30*DAY, side="right")
    compact["max_closes_30d"] = int(np.max(np.arange(1, len(closed)+1) - starts, initial=0))
    compact["open_at_end"] = bool(remaining * spot.c.iat[-1] >= rules.min_notional)
    if audit:
        if spec.order != "market":
            raise ValueError("Cost decomposition requires market fills")
        half = rules.spread_bps / 20000
        spread = sum(opening[f["t"]] * f["qty"] * half for f in fills)
        slip = sum(opening[f["t"]] * f["qty"] * (1 + (half if f["side"] == "buy" else -half))
                   * rules.slippage_bps / 10000 for f in fills)
        equity = pd.Series([v for _, v in marks])
        first = equity.groupby([t // DAY for t, _ in marks]).transform("first")
        unavailable = set(spot.t[spot.v <= 0])
        if any(f["t"] in unavailable for f in fills):
            raise ValueError("No volume on spot fill")
        risk = (result["drawdown"] >= rules.max_drawdown
                or (equity <= first * (1 - rules.daily_loss)).any())
        starts90 = np.searchsorted(closed, closed - 90*DAY, side="right")
        compact.update(half_spread_usdt=spread, slippage_usdt=slip,
                       rounding_usdt=crossing - spread - slip, risk_breach=bool(risk),
                       max_closes_90d=int(np.max(np.arange(1, len(closed)+1) - starts90, initial=0)))
    return compact, result["daily_returns"]


def replay(spot, prices, triggers, hours, family_size, *, spot_only=False, audit=False):
    rules = Rules()
    stress = replace(rules, spread_bps=2*rules.spread_bps, slippage_bps=2*rules.slippage_bps,
                     taker_bps=1.5*rules.taker_bps, maker_bps=1.5*rules.maker_bps)
    quarters = pd.to_datetime(spot.t, unit="ms", utc=True).dt.quarter
    baseline = {s.family:spot_stats(spot, causal(spot, s), s, rules, True)[0] for s in BASE[:2]}
    results = {}
    for name, event in triggers.items():
        target = event.rolling(hours[name], min_periods=1).max()
        # The spot engine consumes only spec.order for precomputed targets.
        base, daily = spot_stats(spot, target, BASE[1], rules, audit=audit)
        adverse, _ = spot_stats(spot, target, BASE[1], stress, audit=audit)
        mc = bootstrap(daily, stable_seed(name), multiplicity=family_size)
        row = {"events":int(event.sum()), "spot":base, "stress":adverse,
               "spot_lower":mc["lower_return"], "spot_status":mc["p_status"],
               "adjusted_p_upper":min(1., mc["p"] * family_size)}
        if audit:
            row["spot_drawdown95"] = mc["drawdown95"]
        if spot_only:
            results[name] = row
            continue
        for label, side in (("long", 1), ("short", -1)):
            result = paired(prices, target, side)
            result["quarters"] = [
                paired(prices[quarters==q], target[quarters==q], side)
                for q in sorted(quarters.unique())
            ]
            row[label] = result
        results[name] = row
    return {"benchmarks":baseline, "rules":results}


def verdict(periods, name):
    trials = [period["rules"][name] for period in periods]
    spot_ok = all(row[k]["net_return"] > 0 and row[k]["drawdown"] < Rules().max_drawdown
                  for row in trials for k in ("spot", "stress"))
    passed = {"spot": spot_ok}
    for label in ("long", "short"):
        passed[label] = all(
            row[label].get("net_pct",0) > 0
            and all(q.get("net_pct",0)>0 and q["closed"]>=12 for q in row[label]["quarters"])
            for row in trials
        )
    return {side:"requires further development" if ok else "reject" for side,ok in passed.items()}


def screen_batch(root, protocol, generate, hours, family_size, *, min_activity=0):
    periods = []
    for year, months in PERIODS:
        spot, prices, hashes = load_inputs(root, year, months)
        data = replay(spot, prices, generate(spot, prices), hours, family_size)
        periods.append({"year":year, "months":months, "archives":hashes,
                        "zero_trade_hours":prices.open_time[prices.volume.eq(0)].tolist(), **data})
    screen = {name:verdict(periods, name) for name in hours}
    for name in hours:
        if any(p["rules"][name]["spot"]["max_closes_30d"] < min_activity for p in periods):
            screen[name]["spot"] = "reject"
    survivors = [name for name, decision in screen.items() if decision["spot"] != "reject"]
    if survivors:
        spot, prices, hashes = load_inputs(root, 2026, 8, spot_only=True)
        signals = generate(spot, prices)
        data = replay(spot, prices, {name:signals[name] for name in survivors},
                      hours, family_size, spot_only=True)
        periods.append({"year":2026, "months":8, "archives":hashes, **data})
        for name in survivors:
            row = data["rules"][name]
            if row["spot"]["max_closes_30d"] < min_activity:
                screen[name]["spot"] = "reject"
            if any(row[k]["net_return"] <= 0 or row[k]["drawdown"] >= Rules().max_drawdown
                   for k in ("spot", "stress")):
                screen[name]["spot"] = "reject"
    return {"protocol":protocol, "new_trials":3*len(hours), "trial_floor":family_size,
            "periods":periods, "screen":screen}


if __name__ == "__main__":
    result = screen_batch(Path(sys.argv[1]), "inventory-v1", events, HOURS, TRIAL_FLOOR)
    print(json.dumps(result, allow_nan=False, indent=2))
