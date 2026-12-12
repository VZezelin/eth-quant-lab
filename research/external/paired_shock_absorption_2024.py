"""Development only. Use PYTHONPATH=worker, with verified 2024 monthly ETHUSDT archives."""
import math
import sys
from pathlib import Path
import pandas as pd
import numpy as np
from ethlab.research import STUDIES, causal, HOUR
from ethlab.config import Rules, DAY, SEED_CASH


def load(folder):
    def monthly(pattern, header=0):
        return pd.concat([pd.read_csv(folder / pattern.format(m), header=header)
                          for m in range(1, 13)], ignore_index=True)
    spot = monthly("ETHUSDT-1h-2024-{:02}.zip", None)
    spot = spot[[0,1,2,3,4,5,7]].set_axis(["t","o","h","l","c","v","q"],axis=1)
    prices = monthly("klines{}.zip")
    marks = monthly("markPriceKlines{}.zip")
    rates = monthly("fundingRate{}.zip")
    times = np.arange(1704067200000,1735689600000,HOUR)
    for index in [spot.t, prices.open_time, marks.open_time]:
        assert np.array_equal(index,times)
    assert (rates.funding_interval_hours == 8).all()
    assert np.array_equal(rates.calc_time // HOUR, times[::8] // HOUR)
    assert (rates.calc_time % HOUR < 60000).all()
    # Hour-open marks approximate settlement prices. Settle existing positions before fills.
    prices["fund"] = 0.
    prices.loc[::8, "fund"] = marks.open.values[::8] * rates.last_funding_rate.values
    prices["vol"] = prices.close.pct_change().rolling(24).std().fillna(0)
    return spot, prices


def simulate(prices, signals, side):
    limits = Rules()
    cash = peak = SEED_CASH
    funding = qty = entry = dd = 0.
    closes = 0
    orders = signals.shift(2, fill_value=0).to_numpy()
    for i, bar in enumerate(prices.itertuples(index=False)):
        if bar.open_time % DAY == 0:
            day_start = cash + qty * (bar.open-entry)
        transfer = -qty * bar.fund
        cash += transfer
        funding += transfer
        active = orders[i] and i < len(prices)-1
        if active and not qty:
            assert prices.vol.iat[i-1] <= limits.vol_ceiling
            capacity = limits.participation * prices.volume.iat[i-1]
            upper = min(capacity, cash * .10 / (bar.open * 1.00165))
            qty = side * math.floor(upper * 1000) / 1000
            assert abs(qty)*bar.open >= limits.min_notional
            rounding = math.ceil if side > 0 else math.floor
            entry = rounding(bar.open * (1 + side*.00065) * 100) / 100
            cash -= abs(qty)*entry*.001
        elif qty and not active:
            assert abs(qty) <= limits.participation * prices.volume.iat[i-1]
            rounding = math.floor if side > 0 else math.ceil
            exit_price = rounding(bar.open * (1 - side*.00065) * 100) / 100
            cash += qty*(exit_price-entry) - abs(qty)*exit_price*.001
            qty = 0.
            closes += 1
        best,worst = (bar.high,bar.low) if side > 0 else (bar.low,bar.high)
        peak = max(peak, cash+qty*(best-entry))
        trough = cash+qty*(worst-entry)
        dd = max(dd, 1-trough/peak)
        if dd>=limits.max_drawdown or trough<=day_start*(1-limits.daily_loss):
            return {"rejected":"risk"}
    return {"net_pct": round(100*(cash/SEED_CASH-1),4), "dd_pct":round(dd*100,4),
            "closed":closes, "funding_usdt":round(funding,3)}


if __name__ == "__main__":
    spot, prices = load(Path(sys.argv[1]))
    quarters = pd.to_datetime(spot.t,unit="ms",utc=True).dt.quarter
    for spec in STUDIES[:2]:
        signal = causal(spot,spec)
        for side in (1,-1):
            print(spec.id,side,simulate(prices,signal,side))
            for quarter in range(1,5):
                mask = quarters==quarter
                print(quarter,simulate(prices[mask],signal[mask],side))
    print("ETH gross %",100*(spot.c.iloc[-1]/spot.o.iloc[0]-1),"USDT %",0)
