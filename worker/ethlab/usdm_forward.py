"""Forward-only ETHUSDT USD-M diagnostic. No order routing or promotion."""
import json
import math
from statistics import median, stdev

from .config import DAY, SEED_CASH
from .db import enc
from .perpetual import FEED, HOUR, SAMPLE_INTERVAL

STUDY = "usdm-impulse-v1"
KEY = STUDY + "/state"
SIDES = {"long": 1, "short": -1}
SETTLEMENT = 8 * HOUR
MAX_WAIT = 2 * SAMPLE_INTERVAL


def initial(now):
    accounts = {side: dict(cash=SEED_CASH, equity=SEED_CASH, peak=SEED_CASH,
                            day_open=SEED_CASH, fees=0., funding=0., dd=0.,
                            extra_cost=0., net=0., stress=0.) for side in SIDES}
    return dict(started=now, asof=now, last_t=0, last_bar=None, accounts=accounts,
                qty=0., pending=None, exit_at=None, halt=None, gaps=0, signals=0,
                closes=0, recent=[], hours=0, qualifying=False)


def impulse(db, bar, rules):
    """Read only the 24 stored bars preceding the new close. Never replay signals."""
    hour = bar["t"] // HOUR
    keys = [FEED + "/hour/" + str(i) for i in range(hour - 23, hour + 1)]
    rows = db.rows("SELECT v FROM kv WHERE k IN (" + ",".join(["?"] * len(keys)) + ")", keys)
    past = sorted((json.loads(row["v"])["bar"] for row in rows), key=lambda b: b["t"])
    if any(b["t"] != bar["t"] - (len(past)-i)*HOUR for i, b in enumerate(past)):
        return False, 0
    if len(past) != 24:
        return False, len(past) + 1
    returns = [b["close"] / a["close"] - 1 for a, b in zip(past, past[1:] + [bar])]
    ok = (bar["close"] >= bar["open"] * 1.0056
          and bar["volume"] > median(b["volume"] for b in past)
          and stdev(returns) <= rules.vol_ceiling)
    return ok, 25


def transfers(sample, since):
    """Require every crossed 00/08/16 UTC settlement before revaluing a pair."""
    end = sample["t"] // SETTLEMENT
    start = since // SETTLEMENT if since else end - 1
    rows = {}
    for row in sample["funding"]:
        period, delay = divmod(row["t"], SETTLEMENT)
        if delay > 60_000 or period in rows or row["t"] > sample["t"]:
            return None
        rows[period] = row
    if end - start > len(rows) or end not in rows:
        return None
    due = [rows.get(i) for i in range(start+1, end+1)]
    return None if None in due else due


def price(sample, side, rules, stress=False):
    """Marketable price, rounding against the account on each side."""
    mid = (sample["ask"] + sample["bid"]) / 2
    half = (sample["ask"] - sample["bid"]) / 2
    factor = 2 if stress else 1
    slip = max(5, rules.slippage_bps) / 10_000
    raw = (mid + side * half * factor) * (1 + side * slip * factor)
    return side * math.ceil(side * raw * 100) / 100


def fee(rules):
    return max(10, rules.taker_bps) / 10_000


def entry_size(state, book, rules):
    # Reserve even the stressed fill and fee within the lower balance's cap.
    balance = min(a["cash"] - a["extra_cost"] for a in state["accounts"].values())
    cap = min(.10, rules.max_position) * balance
    depth = min(book["bidQty"], book["askQty"]) * rules.participation
    upper = price(book, 1, rules, True) * (1 + 1.5 * fee(rules))
    qty = math.floor(min(cap / upper, depth, rules.max_qty) * 1000) / 1000
    if qty < rules.min_qty or qty * price(book, -1, rules, True) < max(20, rules.min_notional):
        return 0.
    return qty


def costs(book, sign, qty, rules):
    px = price(book, sign, rules)
    adverse = price(book, sign, rules, True)
    charge = qty * px * fee(rules)
    extra = qty * (sign * (adverse-px) + 1.5 * fee(rules) * adverse) - charge
    return px, charge, extra


def fill(state, book, qty, opening, rules):
    record = dict(t=book["t"], qty=qty, action="open" if opening else "close",
                  bid=book["bid"], ask=book["ask"], signal=state["signal_at"])
    for side, sign in SIDES.items():
        a = state["accounts"][side]
        px, charge, extra = costs(book, sign if opening else -sign, qty, rules)
        a["fees"] += charge
        a["extra_cost"] += extra
        a["cash"] -= charge
        if opening:
            a["entry"] = px
        else:
            a["cash"] += sign * qty * (px - a.pop("entry"))
        record[side] = dict(price=px, fee=charge)
    state.update(qty=qty if opening else 0., pending=None,
                 exit_at=book["t"] + 6*HOUR if opening else None)
    if not opening:
        state["closes"] += 1
    state["recent"] = (state["recent"] + [record])[-8:]
    return record


def mark(state, book, rules):
    for side, sign in SIDES.items():
        a = state["accounts"][side]
        equity = a["cash"]
        extra = a["extra_cost"]
        if state["qty"]:
            px, charge, exit_extra = costs(book, -sign, state["qty"], rules)
            equity += sign * state["qty"] * (px - a["entry"]) - charge
            extra += exit_extra
        a["equity"] = equity
        a["net"] = equity / SEED_CASH - 1
        a["stress"] = (equity - extra) / SEED_CASH - 1
        a["peak"] = max(a["peak"], equity)
        a["dd"] = max(a["dd"], 1 - equity / a["peak"])
        if a["dd"] >= min(.015, rules.max_drawdown) or equity <= a["day_open"]*(1-rules.daily_loss):
            state["halt"] = state["halt"] or side + " risk limit"


def status(state, paused, t):
    if paused:
        return "paused"
    if state["qty"]:
        return "exit pending" if state["halt"] or t >= state["exit_at"] else "holding"
    if state["halt"]:
        return "stopped"
    if state["pending"] is not None:
        return "entry pending"
    return "warming up" if state["hours"] < 25 else "watching"


def advance(db, state, book, now, rules):
    t, bar = book["t"], book["bar"]
    last = state["last_t"]
    gap = bool(last and (t-last > MAX_WAIT or db.get("leader_since", 0) > state["asof"]))
    paused = db.get("kill", False)
    if gap or paused:
        state["pending"] = None
        if state["qty"]:
            state["exit_at"] = min(state["exit_at"], now + rules.latency_ms)
    due = transfers(book, last if state["qty"] else None)
    if due is None:
        state.update(status="funding incomplete", pending=None)
        return None
    state["gaps"] += int(gap)
    for side, sign in SIDES.items():
        a = state["accounts"][side]
        if last // DAY != t // DAY:
            a["day_open"] = a["equity"]
        for row in due:
            delta = -sign * state["qty"] * row["rate"] * row["mark"]
            a["cash"] += delta
            a["funding"] += delta

    fresh = state["last_bar"] != bar["t"]
    state.update(last_t=t, last_bar=bar["t"], asof=now)
    record = None
    if state["qty"]:
        if not paused and t >= state["exit_at"] and min(book["bidQty"], book["askQty"]) >= state["qty"]:
            record = fill(state, book, state["qty"], False, rules)
    elif not paused and not state["halt"]:
        if state["pending"] is not None:
            if now - state["pending"] > MAX_WAIT:
                state["pending"] = None
            elif t >= state["pending"] + rules.latency_ms:
                qty = entry_size(state, book, rules)
                state["pending"] = None
                if qty:
                    record = fill(state, book, qty, True, rules)
        elif fresh:
            event, state["hours"] = impulse(db, bar, rules)
            if (event and state["started"] < bar["t"] + HOUR
                    and now - (bar["t"] + HOUR) <= MAX_WAIT):
                state.update(signal_at=now, pending=now)
                state["signals"] += 1
    mark(state, book, rules)
    if state["halt"] and state["qty"]:
        state["exit_at"] = min(state["exit_at"], now + rules.latency_ms)
    state["status"] = status(state, paused, t)
    return record


def process(db, book, now, rules):
    """Consume each verified sample at most once, on the single worker leader."""
    with db.tx():
        if db.pg:
            db.sql("SELECT pg_advisory_xact_lock(575621914)")
        reserved = db.get("external_reservations", {}).get(STUDY)
        if not reserved or reserved["slots"] != 2 or reserved["day"] > now // DAY:
            return
        state = db.get(KEY) or initial(now)
        if book["t"] <= state["last_t"]:
            return
        record = advance(db, state, book, now, rules)
        if record:
            db.set(STUDY + "/fill/" + str(book["t"]), record)
        db.set(KEY, state)
    print("PERP_DIAGNOSTIC", enc(dict(study=STUDY, status=state["status"], hours=state["hours"],
          t=book["t"], closes=state["closes"], signals=state["signals"], qty=state["qty"],
          gaps=state["gaps"], action=record and record["action"])), flush=True)
