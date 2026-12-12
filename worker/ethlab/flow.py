"""Hourly closed-bar conditions registered in research/external/flow_20261212.md."""
import json
from pathlib import Path
import numpy as np

HORIZONS = {
    "ticket_divergence": 36, "crowd_exhaustion": 24, "stale_price": 36,
    "vwap_stair": 24, "wick_transfer": 36, "downside_decay": 24,
    "thin_retest": 48, "slow_build": 48, "failed_auction": 24,
    "overnight_inventory": 16, "churn_release": 36, "turnover_drought": 48,
}
SHORT_HORIZONS = {
    "price_repair": 8, "range_imbalance": 12,
    "liquidity_return": 8, "path_reset": 12,
}

def development_scores():
    """Apply the frozen three-period screen before any control admission."""
    periods = {(2024, 12), (2025, 9), (2026, 8)}
    results = {}
    with Path(__file__).with_name("flow_20261212.jsonl").open() as rows:
        for line in rows:
            row = json.loads(line)
            if "stress" in row:
                versions = results.setdefault(row["version"], {})
                versions[(row["year"], row["months"])] = row
    return {version: dict(positive=all(r["net"] > 0 for r in records.values()),
                          stressed=all(r["stress"] > 0 for r in records.values()),
                          drawdown=max(r["dd"] for r in records.values()))
            for version, records in results.items() if records.keys() == periods}


DEVELOPMENT = development_scores()


def event(bars, family):
    close = bars.c
    quote = bars.q.where(bars.q > 0)
    count = bars.n.where(bars.n > 0)
    ticket = quote / count
    volume = bars.v.where(bars.v > 0)
    price = quote / volume
    change = close.pct_change(fill_method=None)

    def vwap(hours):
        return quote.rolling(hours).sum() / volume.rolling(hours).sum()

    def prior_high(hours):
        return bars.h.shift().rolling(hours).max()

    if family == "price_repair":
        below = close < price
        repair = (close > price) & below.shift(1, fill_value=False) & below.shift(2, fill_value=False)
        return repair & (bars.l > bars.l.shift()) & (ticket > ticket.shift().rolling(24).median())
    if family == "range_imbalance":
        lower = np.minimum(bars.o, close) - bars.l
        upper = bars.h - np.maximum(bars.o, close)
        defended = lower.rolling(4).sum() > 2 * upper.rolling(4).sum()
        return defended & (close > bars.h.shift()) & (close > close.shift(24))
    if family == "liquidity_return":
        # Five strictly preceding observations at the same hour UTC.
        same_hour = np.column_stack([count.shift(24 * day) for day in range(1, 6)])
        typical = count.astype(float)
        typical[:] = np.median(same_hour, axis=1)
        transition = (count > typical) & (count.shift() < typical.shift())
        return transition & (close > prior_high(2)) & (ticket > ticket.shift())
    if family == "path_reset":
        travel = close.diff().abs().shift().rolling(24).sum()
        displacement = close.shift() - close.shift(25)
        level = vwap(6).shift()
        return ((displacement > 0) & (displacement < .20 * travel) &
                (close > level) & (close.shift() < level))
    if family == "ticket_divergence":
        large = ticket > 1.8 * ticket.shift().rolling(72).median()
        sparse = count < count.shift().rolling(72).median()
        return large & sparse & (close > prior_high(12))
    if family == "crowd_exhaustion":
        busy = count > 2 * count.shift().rolling(48).median()
        small = ticket < .75 * ticket.shift().rolling(48).median()
        return busy & small & (close < .98 * close.shift(6)) & (close > price)
    if family == "stale_price":
        busy = quote.shift().rolling(3).sum() > 6 * quote.shift(4).rolling(72).median()
        flat = (close.shift() / close.shift(4) - 1).abs() < .004
        return busy & flat & (close > prior_high(3))
    if family == "vwap_stair":
        block = vwap(8)
        rising = (block > block.shift(8)) & (block.shift(8) > block.shift(16))
        flat = (close / close.shift(24) - 1).abs() <= .005
        return rising & (block > block.shift(16) * 1.01) & flat
    if family == "wick_transfer":
        width = (bars.h - bars.l).replace(0, np.nan)
        lower = (np.minimum(bars.o, close) - bars.l) / width
        upper = (bars.h - np.maximum(bars.o, close)) / width
        defended = (lower > .55).rolling(6).sum().shift() >= 2
        return defended & (upper.rolling(6).max().shift() <= .55) & (close > prior_high(6))
    if family == "downside_decay":
        prior = change.shift()
        downside = prior.clip(upper=0).pow(2).rolling(24).sum()
        upside = prior.clip(lower=0).pow(2).rolling(24).sum()
        calm = change.rolling(6).min() >= -.003
        return (downside > 2 * upside) & calm & (close > prior_high(6))
    if family == "thin_retest":
        shock = (change > .015) & (quote > 2 * quote.shift().rolling(48).median())
        level = price.shift(6)
        return (shock.shift(6, fill_value=False) & (bars.l < level) &
                (close > level) & (quote < .5 * quote.shift(6)))
    if family == "slow_build":
        steady = (change > 0).rolling(24).sum() >= 16
        return (steady & (close > 1.01 * close.shift(24)) &
                (change.rolling(24).max() <= .008) & (price > vwap(48).shift()))
    if family == "failed_auction":
        level = bars.h.shift(13).rolling(48).max()
        excess = prior_high(12) > level * 1.01
        large = ticket > ticket.shift().rolling(48).median()
        return excess & (close < level) & (close.shift() > level) & large
    if family == "overnight_inventory":
        end = (bars.t // 3600000) % 24 == 7
        recovery = (close > price) & (close.shift() > price.shift())
        return end & (close < .985 * close.shift(8)) & recovery & (close > vwap(8))
    if family == "churn_release":
        choppy = change.abs().shift().rolling(12).sum() > .04
        flat = (close.shift() / close.shift(13) - 1).abs() < .005
        return choppy & flat & (change > .008) & (count < count.shift().rolling(12).mean())
    if family == "turnover_drought":
        baseline = quote.shift(7).rolling(72).mean()
        quiet = quote.shift().rolling(6).mean() < .45 * baseline
        return quiet & (quote > baseline) & (close > prior_high(6))
    raise ValueError("Unknown flow condition")
