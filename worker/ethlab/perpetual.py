"""Read-only ETHUSDT perpetual research. One frozen rule, three directions."""
import hashlib
import calendar
import os
import math
import requests
import numpy as np
import pandas as pd
from .config import DAY, MINUTE, Rules, SEED_CASH
from .db import enc, now_ms
from .market import zipped_rows

HOUR = 60 * MINUTE
ROOT = "https://data.binance.vision/data/futures/um/monthly"
KEY = "perp-reclaim-v1"
MODES = ("long", "short", "both")
COST = .00165  # Per side: 10 bps fee, 1.5 half-spread, 5 slippage.

def archive(kind, month):
    suffix = "" if kind == "fundingRate" else "/1h"
    tag = "fundingRate" if not suffix else "1h"
    url = f"{ROOT}/{kind}/ETHUSDT{suffix}/ETHUSDT-{tag}-{month}.zip"
    def get(url):
        reply = requests.get(url, timeout=(4, 12))
        reply.raise_for_status()
        return reply
    digest = get(url+".CHECKSUM").text.split()[0].lower()
    blob = get(url).content
    if len(blob)>2000000 or hashlib.sha256(blob).hexdigest()!=digest:
        raise ValueError("Invalid futures archive")
    return list(zipped_rows(blob))

def history(month):
    bars = archive("klines",month)
    marks = archive("markPriceKlines",month)
    rates = archive("fundingRate",month)
    def stamp(x):
        return int(x) if int(x)<10**14 else int(x)//1000
    data = [[stamp(b[0]), *map(float,b[1:6])] for b in bars]
    df = pd.DataFrame(data,columns=["t","o","h","l","c","v"]).set_index("t")
    first = int(pd.Timestamp(month+"-01",tz="UTC").timestamp()*1000)
    hours = calendar.monthrange(int(month[:4]),int(month[5:]))[1]*24
    expected = np.arange(first,first+hours*HOUR,HOUR)
    if not np.array_equal(df.index,expected) or [stamp(b[0]) for b in marks]!=list(expected):
        raise ValueError("Incomplete futures price history")
    if (not np.isfinite(df.to_numpy()).all() or (df <= 0).any().any()
            or (df.h < df[["o", "c"]].max(axis=1)).any()
            or (df.l > df[["o", "c"]].min(axis=1)).any()):
        raise ValueError("Invalid perpetual prices or volume")
    df["fund"] = 0.
    if not rates:
        raise ValueError("Missing funding")
    seen = set()
    for ts,interval,rate,*_ in rates:
        tick = stamp(ts)//HOUR*HOUR
        if tick in seen or tick not in df.index or stamp(ts)-tick>60000:
            raise ValueError("Unexpected funding schedule")
        seen.add(tick)
        # Hour-open mark approximates settlement mark at the funding timestamp.
        mark = float(marks[(tick-first)//HOUR][1])
        if not math.isfinite(mark) or mark <= 0 or not math.isfinite(float(rate)):
            raise ValueError("Invalid settlement")
        df.loc[tick, "fund"] = float(rate) * mark
    if max(np.diff([first-HOUR]+sorted(seen)+[first+hours*HOUR]))>9*HOUR:
        raise ValueError("Funding gap")
    return df

def signals(df):
    x = df.copy()
    x.index = pd.to_datetime(x.index,unit="ms",utc=True)
    four = x.c.resample("4h").last()
    trend = four.rolling(20).mean().diff(3)
    regime = np.sign(trend.shift(1)).reindex(x.index,method="ffill")
    avg = x.c.rolling(12).mean()
    buy = (regime>0)&(x.l.shift(1)<=avg.shift(1))&(x.c>x.h.shift(1))
    sell = (regime<0)&(x.h.shift(1)>=avg.shift(1))&(x.c<x.l.shift(1))
    ls = pd.Series(np.nan,index=x.index)
    ss = ls.copy()
    ls[buy]=1
    ls[(regime<=0)|(x.c<avg)]=0
    ss[sell]=-1
    ss[(regime>=0)|(x.c>avg)]=0
    return ls.ffill().fillna(0).to_numpy(),ss.ffill().fillna(0).to_numpy()

def replay(df, start, end):
    """Monthly diagnostics only. Keep the old qualification ledger sealed."""
    rules = Rules()
    long, short = signals(df)
    idx = np.flatnonzero((df.index >= start) & (df.index < end))
    volatility = df.c.pct_change(fill_method=None).rolling(24).std()
    output = {}
    for mode, signal in zip(MODES, (long, short, long + short)):
        cash = peak = day_open = SEED_CASH
        qty = draw = costs = funding = 0.
        trades = 0
        halted = False
        for i in idx:
            price = float(df.o.iloc[i])
            if df.index[i] % DAY == 0:
                day_open = cash
            transfer = -qty * float(df.fund.iloc[i])
            cash += transfer
            funding += transfer
            side = int(signal[i-2]) if i >= 2 else 0
            if side != np.sign(qty):
                trades += int(qty != 0)
                exit_cost = abs(qty) * price * COST
                costs += exit_cost
                cash -= exit_cost
                qty = 0.
                if side and i and volatility.iloc[i-1] <= rules.vol_ceiling:
                    capacity = rules.participation * float(df.v.iloc[i-1])
                    size = min(capacity, rules.max_qty, .10 * max(0, cash) / (price * (1 + COST)))
                    size = math.floor(size * 1000) / 1000
                    if size * price >= rules.min_notional:
                        qty = side * size
                        entry_cost = size * price * COST
                        costs += entry_cost
                        cash -= entry_cost
            low, high = float(df.l.iloc[i]), float(df.h.iloc[i])
            extremes = (qty * (low - price), qty * (high - price))
            peak = max(peak, cash + max(extremes))
            trough = cash + min(extremes)
            draw = max(draw, 1 - trough / peak)
            if draw >= rules.max_drawdown or trough <= day_open * (1 - rules.daily_loss):
                halted = True
                break
            last = i == idx[-1]
            mark = float(df.c.iloc[i]) if last else float(df.o.iloc[i+1])
            cash += qty * (mark - price)
            if last:
                exit_cost = abs(qty) * mark * COST
                costs += exit_cost
                cash -= exit_cost
                draw = max(draw, 1 - cash / peak)
                halted = draw >= rules.max_drawdown or cash <= day_open * (1 - rules.daily_loss)
        output[mode] = dict(net=None if halted else round(cash / SEED_CASH - 1, 6),
                            dd=round(draw, 6), closed=trades, risk_breach=bool(halted),
                            costs_usdt=costs, funding_usdt=funding, qualifying=False)
    return output


# Only market measurements go into this ledger. Legacy shadow balances stay isolated.
FEED = "ethusdt-usdm-sample-v1"
COLLECTOR = "https://eth-quant-lab.vercel.app/api/perp-observation"
SAMPLE_INTERVAL = 5 * MINUTE
COLLECTOR_TIMEOUT = (5, 25)


def safe_sample_time(t):
    # A response requested at hh:59:59 may reach us after the hour rolls.
    # Allow a full collector timeout before the boundary and wait for the
    # new contract book, mark and closed kline to catch up afterwards.
    boundary = (t + sum(COLLECTOR_TIMEOUT) * 1000) // HOUR * HOUR
    return max(t, boundary + 15_000)


class InvalidSample(ValueError):
    """Only fixed, non-sensitive validation messages may be published."""


def validate_sample(sample, now, max_age_s):
    def positive(value):
        return type(value) in (int, float) and math.isfinite(value) and value > 0

    if sample["symbol"] != "ETHUSDT":
        raise InvalidSample("Unexpected futures contract")
    for key in ("sampled", "t", "markTime"):
        stamp = sample[key]
        if type(stamp) is not int or not -1000 <= now - stamp <= max_age_s * 1000:
            raise InvalidSample("Stale perpetual observation")
    if not all(positive(sample[key]) for key in ("bid", "ask", "bidQty", "askQty", "mark", "index")):
        raise InvalidSample("Invalid perpetual quote")
    if sample["bid"] >= sample["ask"]:
        raise InvalidSample("Crossed futures book")
    bar = sample["bar"]
    if (type(bar["t"]) is not int or bar["t"] != now // HOUR * HOUR - HOUR
            or min(sample["t"], sample["markTime"], sample["sampled"]) < bar["t"] + HOUR
            or not all(positive(bar[k]) for k in ("open", "high", "low", "close", "volume"))
            or not bar["low"] <= min(bar["open"], bar["close"])
            or not max(bar["open"], bar["close"]) <= bar["high"]):
        raise InvalidSample("Invalid closed futures bar")
    rates = sample["funding"]
    if not isinstance(rates, list) or not 1 <= len(rates) <= 4:
        raise InvalidSample("Missing funding history")
    previous = None
    for item in rates:
        stamp = item["t"]
        if (type(stamp) is not int or stamp > now or not positive(item["mark"])
                or type(item["rate"]) not in (int, float) or not math.isfinite(item["rate"])
                or (previous is not None and not 0 < stamp - previous <= 9 * HOUR)):
            raise InvalidSample("Invalid funding history")
        previous = stamp
    if now - previous > 9 * HOUR:
        raise InvalidSample("Stale funding")


def observe(db, t):
    token = os.environ["LAB_SNAPSHOT_TOKEN"]
    response = requests.post(COLLECTOR, headers={"Authorization": "Bearer " + token},
                             timeout=COLLECTOR_TIMEOUT, allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200 or len(response.content) > 8192:
        raise ValueError("Invalid sample response")
    sample = response.json()
    now = now_ms()
    rules = Rules.load(db.get("rules", {}))
    validate_sample(sample, now, rules.max_age_s)
    with db.tx():
        if db.pg:
            db.sql("SELECT pg_advisory_xact_lock(575621914)")
        if db.get(FEED + "/latest", {}).get("t", 0) >= sample["t"]:
            return
        bucket = FEED + "/hour/" + str(sample["bar"]["t"] // HOUR + 1)
        if db.get(bucket) is None:
            db.set(bucket, sample)
        db.set(FEED + "/latest", sample)
        db.set(FEED + "/status", dict(state="observed", at=now))
    print("PERP_OBSERVED", enc(dict(t=sample["t"], age_ms=now-sample["t"],
          mark_age_ms=now-sample["markTime"], received=now,
          mark=sample["mark"], funding_t=sample["funding"][-1]["t"],
          bar=sample["bar"]["t"], source="binance-usdm")), flush=True)
    # The quote remains usable for monitoring even if a diagnostic fails.
    from . import usdm_forward
    try:
        usdm_forward.process(db, sample, now, rules)
    except Exception as error:
        print("PERP_DIAGNOSTIC_ERROR", type(error).__name__, flush=True)


def sample_market(db, t):
    state = db.get(FEED + "/status", {})
    if t < state.get("retry_at", 0) or t - state.get("at", -SAMPLE_INTERVAL) < SAMPLE_INTERVAL:
        return
    try:
        observe(db, t)
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        response = getattr(error, "response", None)
        code = response.status_code if response is not None else None
        wait = DAY if code in (403, 451) else 3 * SAMPLE_INTERVAL if code == 429 else SAMPLE_INTERVAL
        retry = t + wait
        reason = str(error) if isinstance(error, InvalidSample) else type(error).__name__
        db.set(FEED + "/status", dict(state="unavailable", at=t, code=code, retry_at=retry, reason=reason))
        print("PERP_LIVE_UNAVAILABLE", code or reason, "retry_at", retry, flush=True)


def prospective_month(db,t):
    # Only months that started after registration can enter this forward record.
    anchor=db.get(KEY+"/forward_start")
    if anchor is None:
        db.set(KEY+"/forward_start",t)
        return
    now=pd.Timestamp(t,unit="ms",tz="UTC")
    month=now.normalize().replace(day=1)-pd.offsets.MonthBegin(1)
    if int(month.timestamp()*1000)<anchor:
        return
    period=month.strftime("%Y-%m")
    key=KEY+"/forward_month/"+period
    if db.get(key) is not None:
        return
    prev=history((month-pd.offsets.MonthBegin(1)).strftime("%Y-%m"))
    new=history(period)
    results=replay(pd.concat([prev,new]),new.index[0],new.index[-1]+HOUR)
    db.set(key, dict(results, protocol="limited-diagnostic-v2"))
    print("PERP_FORWARD_MONTH",period,results,flush=True)

def cycle(db, t):
    # A late monthly archive must never stop collection of fresh market data.
    sample_market(db, t)
    if db.get(KEY + "/result") is not None and db.get(KEY + "/archive_hour") != t // HOUR:
        db.set(KEY + "/archive_hour", t // HOUR)
        prospective_month(db, t)
    # The worker may start this cycle after a long research batch. Schedule from
    # the actual observation, including when resuming a partially elapsed wait.
    state = db.get(FEED + "/status", {})
    if state.get("state") == "observed":
        due = state["at"] + SAMPLE_INTERVAL
        return due if due > t else t + SAMPLE_INTERVAL
    # Keep checking for monthly archives while the live feed is cooling down.
    return min(t + SAMPLE_INTERVAL, max(t + 1000, state.get("retry_at", t + SAMPLE_INTERVAL)))
