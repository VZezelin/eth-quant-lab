"""Development-only matched USD-M accounting and Q1 gates."""
import math

import numpy as np
import pandas as pd

from inventory_v1 import replay, bootstrap, stable_seed, DAY, SEED_CASH, Rules
from combinations_20261212 import history


def inputs(folder):
    spot, prices = history(folder, 2024, 3)
    for frame in (spot[["o", "h", "l", "c"]], prices[["open", "high", "low", "close"]]):
        o, h, l, c = frame.to_numpy().T
        if (not np.isfinite(frame.to_numpy()).all() or np.any(l <= 0)
                or np.any(l > np.minimum(o, c)) or np.any(h < np.maximum(o, c))):
            raise ValueError("Invalid Q1 OHLC")
    for volume in (spot.v, prices.volume):
        if not np.isfinite(volume).all() or volume.lt(0).any():
            raise ValueError("Invalid Q1 volume")
    for m in range(1, 4):
        marks = pd.read_csv(folder / f"markPriceKlines-2024-{m:02}.zip", usecols=["open"]).open
        if not np.isfinite(marks).all() or not marks.gt(0).all():
            raise ValueError("Invalid Q1 mark price")
    if not np.isfinite(prices.fund).all():
        raise ValueError("Invalid settlement")
    return spot, prices


def max_closed(times, days):
    t = np.array(times, dtype=np.int64)
    start = np.searchsorted(t, t - days * DAY, side="right")
    return int(np.max(np.arange(1, len(t)+1) - start, initial=0))


def matched(prices, target, *, stress=False):
    """One absolute quantity per entry, independently marked balances."""
    r = Rules()
    sides = np.array([1., -1.])
    cash = np.full(2, SEED_CASH)
    peak, day_start = cash.copy(), cash.copy()
    dd, fees, rounding, funding, entry, gross = np.zeros((6, 2))
    qty = raw_entry = spread = slip = 0.
    fee_rate = .0015 if stress else .001
    half, impact = (.0003, .001) if stress else (.00015, .0005)
    active = target.shift(2, fill_value=0).astype(bool).to_numpy()
    closed, daily = [], [cash.copy()]
    truncated = False
    for i, bar in enumerate(prices.itertuples(index=False)):
        t = bar.open_time
        if t % DAY == 0:
            day_start = cash + sides * qty * (bar.open - entry)
        transfer = -sides * qty * bar.fund
        cash += transfer
        funding += transfer
        want = active[i] and i < len(prices)-1
        if want != bool(qty):
            if bar.volume <= 0:
                return {"rejected": "no fill volume", "at": t}
            capacity = min(r.max_qty, r.participation * prices.volume.iat[i-1])
            signs = sides if want else -sides
            raw = bar.open * (1 + signs * (half + impact))
            px = signs * np.ceil(signs * raw * 100) / 100
            if want:
                if prices.vol.iat[i-1] > r.vol_ceiling:
                    return {"rejected": "volatility guard", "at": t}
                cap = min(capacity, .10 * cash.min() / (px.max() * (1 + fee_rate)))
                qty = math.floor(cap * 1000) / 1000
                entry, raw_entry = px, bar.open
            if qty > capacity or qty * px.min() < r.min_notional:
                return {"rejected": "liquidity or minimum size", "at": t}
            fees += qty * px * fee_rate
            cash -= qty * px * fee_rate
            spread += qty * bar.open * half
            slip += qty * bar.open * impact
            rounding += qty * signs * (px - raw)
            if not want:
                cash += sides * qty * (px - entry)
                gross += sides * qty * (bar.open - raw_entry)
                qty = 0.
                truncated = bool(active[i])
                if not truncated:
                    closed.append(t)
        best = np.array([bar.high, bar.low])
        peak = np.maximum(peak, cash + qty * sides * (best - entry))
        trough = cash + qty * sides * (best[::-1] - entry)
        dd = np.maximum(dd, 1 - trough / peak)
        if np.any(dd >= r.max_drawdown) or np.any(trough <= day_start * (1 - r.daily_loss)):
            return {"rejected": "risk guard", "at": t, "drawdowns": dd.tolist()}
        if (t + 3600000) % DAY == 0:
            daily.append(cash + qty * sides * (bar.close - entry))
    cost = fees + rounding + spread + slip
    if not np.allclose(cash - SEED_CASH, gross + funding - cost, atol=1e-7, rtol=0):
        raise ArithmeticError("USD-M cash reconciliation")
    returns = np.array(daily[1:]) / np.array(daily[:-1]) - 1
    return {label: dict(net_pct=100*(cash[j]/SEED_CASH-1), dd_pct=100*dd[j],
                        closed=len(closed), truncated=truncated, funding_usdt=funding[j],
                        fees=fees[j], half_spread_usdt=spread, slippage_usdt=slip,
                        rounding_usdt=rounding[j], execution_cost_usdt=cost[j],
                        gross_usdt=gross[j], max_closes_30d=max_closed(closed, 30),
                        max_closes_90d=max_closed(closed, 90), daily=returns[:, j].tolist())
            for j, label in enumerate(("long", "short"))}


def screen(spot, prices, name, event, trials, *, contracts_only=False):
    triggers = {} if contracts_only else {name: event}
    data = replay(spot, prices, triggers, {name: 6}, trials, spot_only=True, audit=True)
    result = data["rules"].setdefault(name, {"events": int(event.sum())})
    target = event.rolling(6, min_periods=1).max()
    pair, stress = matched(prices, target), matched(prices, target, stress=True)
    reasons = {}
    accounts = ("long", "short") if contracts_only else ("spot", "long", "short")
    for label in accounts:
        failed = reasons[label] = []
        if label == "spot":
            row, adverse = result[label], result["stress"]
            net, stressed = row["net_return"], adverse["net_return"]
            p, low, tail = result["adjusted_p_upper"], result["spot_lower"], result["spot_drawdown95"]
            if row["max_closes_30d"] < 20:
                failed.append("activity_30d")
            if any(v["risk_breach"] for v in (row, adverse)):
                failed.append("risk")
        else:
            row = result[label] = dict(pair.get(label, pair))
            row["stress"] = adverse = dict(stress.get(label, stress))
            adverse.pop("daily", None)
            if "rejected" in row:
                failed.append(row["rejected"])
                continue
            mc = bootstrap(row.pop("daily"), stable_seed(name + "/" + label), multiplicity=trials)
            p, low, tail = min(1., mc["p"]*trials), mc["lower_return"], mc["drawdown95"]
            row.update(adjusted_p_upper=p, lower_return=low, drawdown95=tail, p_status=mc["p_status"])
            if row["max_closes_90d"] < 12:
                failed.append("activity_90d")
            net, stressed = row["net_pct"], adverse.get("net_pct", 0.)
        if net <= 0:
            failed.append("net")
        if stressed <= 0:
            failed.append("stress")
        if p >= .05 or low is None or low <= 0 or tail is None or tail >= Rules().max_drawdown:
            failed.append("statistics")
    decision = {k: "reject" if errors else "requires further development" for k, errors in reasons.items()}
    return dict(status="development", trials=trials, screen=decision, failures=reasons, **data)
