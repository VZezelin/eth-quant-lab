"""Prospective ETH spot experiments. No exchange client, backfill or account promotion."""
from collections import Counter
from dataclasses import asdict
import json
import math
import random
import secrets

from .config import DAY, MINUTE, SEED_CASH
from .db import enc, now_ms
from .execution import Account, fill, step_floor

KEY = "forward/v1"
VIEW = KEY + "/view"
HOUR = 60 * MINUTE
SLOTS = 8
# Each distinct pair is drawn at most once. Exit/size changes cannot re-enter the pool.
FAMILIES = (
    "sell_absorption", "ask_vacuum", "bid_reload", "large_ticket_turn",
    "impact_decay", "quiet_escape", "false_flush", "depth_rotation",
    "thin_push", "buy_persistence", "bid_migration", "pressure_release",
)
FILTERS = ("bid_share", "flow_turn", "above_vwap", "pace", "price_floor", "tightening")


def initialise(seed=None):
    return dict(seed=secrets.randbits(48) if seed is None else seed, active=[], archive=[],
                samples=[], last=0, update=0, recent=[], rounds=0, breaks=0, observed=0,
                next_log=0, start=0, daily={}, tape_id=0)


def ticket(family, gate, t, mid, cap, phase="explore"):
    return dict(id=f"f1/{family}/{gate}", family=family, gate=gate, phase=phase,
                start=t, base=mid, cap=cap, account=asdict(Account()), last=0,
                coverage=0, net=0., stress=0., hold=0., dd=0., costs=0., fees=0.,
                fills=0, closes=0, wins=0, triggers=0, entered=0, cooldown=0,
                pending=None, exit=None, stop=None, peak_price=0., best=0.)


def replenish(s, t, mid, r):
    day = str(t // DAY)
    if day not in s["daily"]:
        s["daily"] = {day: 0}
    used = {a["id"] for a in s["active"] + s["archive"]}
    losses = Counter(a["family"] for a in s["archive"] if a["net"] < 0)
    booked = {a["family"] for a in s["active"]}
    rng = random.Random(s["seed"] + s["rounds"])
    families = list(FAMILIES)
    rng.shuffle(families)
    families.sort(key=lambda f: sum(a["family"] == f for a in s["archive"]))
    for fam in families:
        if len(s["active"]) >= min(SLOTS, r.max_active) or s["daily"][day] >= min(SLOTS, r.trials_per_day):
            break
        if fam in booked or losses[fam] >= 2:
            continue
        implied = {"large_ticket_turn":"flow_turn","pressure_release":"flow_turn",
                   "depth_rotation":"bid_share"}
        gates = [g for g in FILTERS if g != implied.get(fam) and f"f1/{fam}/{g}" not in used]
        if not gates:
            continue
        a = ticket(fam, rng.choice(gates), t, mid, min(.10, r.max_position))
        s["active"].append(a)
        s["daily"][day] += 1
        s["rounds"] += 1


def features(rows):
    # Four blocks of four successive book observations, about 40 seconds each.
    def block(chunk):
        n = sum(p["n"] for p in chunk)
        vol = sum(p["vol"] for p in chunk)
        dollars = sum(p["dollars"] for p in chunk)
        avg = lambda k: sum(p[k] for p in chunk) / len(chunk)
        return dict(flow=2 * sum(p["buy"] for p in chunk) / vol - 1,
                    ticket=dollars/n, n=n, vwap=dollars/vol, move=chunk[-1]["mid"]/chunk[0]["prev"] - 1,
                    bid=avg("bid5"), ask=avg("ask5"), front=avg("front"),
                    low=min(p["mid"] for p in chunk), high=max(p["mid"] for p in chunk))
    a,b,c,d = [block(rows[i:i+4]) for i in (0,4,8,12)]
    px = rows[-1]["mid"]
    share = lambda v: v["bid"] / (v["bid"] + v["ask"])
    flags = {
        "sell_absorption": c["flow"] < -.35 and c["move"] > -.0004 and d["move"] > 0,
        "ask_vacuum": d["ask"] < .58*c["ask"] and d["bid"] >= .8*c["bid"] and d["flow"] > 0,
        "bid_reload": b["bid"] > 1.3*c["bid"] and d["bid"] > 1.4*c["bid"] and px >= c["low"],
        "large_ticket_turn": d["ticket"] > 1.6*c["ticket"] and d["flow"] > .25 and c["flow"] < 0,
        "impact_decay": b["move"] < 0 and c["flow"] < -.2 and c["move"] > b["move"]*.4 and px > c["vwap"],
        "quiet_escape": c["high"] - c["low"] < .6*(b["high"]-b["low"]) and px > c["high"] and d["flow"] > 0,
        "false_flush": c["low"] < min(a["low"],b["low"]) and px > b["low"] and d["flow"] > .1,
        "depth_rotation": share(c) < .42 and share(d) > .55 and d["front"] > c["front"],
        "thin_push": d["ticket"] < .7*c["ticket"] and d["move"] > .0003 and d["ask"] < c["ask"],
        "buy_persistence": min(c["flow"],d["flow"]) > .2 and d["move"] > 0 and d["n"] > b["n"],
        "bid_migration": d["front"] > c["front"]+.15 and d["bid"] > c["bid"] and d["move"] >= 0,
        "pressure_release": b["flow"] < -.3 and c["flow"] < 0 and d["flow"] > .1 and px > c["vwap"],
    }
    gates = dict(bid_share=share(d) > .50, flow_turn=d["flow"] > c["flow"] + .1,
                 above_vwap=px > (a["vwap"]+b["vwap"]+c["vwap"])/3,
                 pace=d["n"] >= (a["n"] + b["n"])/2,
                 price_floor=d["low"] >= c["low"], tightening=d["ask"] < (a["ask"]+b["ask"])/2)
    return flags, gates


def summary(a):
    return {k:v for k,v in a.items() if k not in ("account","pending","peak_price","base","cooldown","last","exit")}


def mark(a, account, bid, mid):
    value = account.equity(bid)
    account.peak = max(account.peak, value)
    a["dd"] = max(a["dd"], 1-value/account.peak)
    a["net"] = value/SEED_CASH - 1
    a["stress"] = a["net"] - a["costs"]/SEED_CASH
    a["hold"] = a["cap"]*(mid/a["base"]-1)


def advance(a, q, t, r, trigger, vol):
    """The observation used for a fill must itself occur after the order's latency."""
    act = Account(**a["account"])
    bid, ask, observed = q["bid"], q["ask"], q["t"]
    mid = (bid+ask)/2
    if a["last"] and 0 < observed-a["last"] <= 20000:
        a["coverage"] += observed-a["last"]
    a["last"] = observed
    mark(a, act, bid, mid)
    target, reason = act.risk(t, bid, vol, r, 1.)
    cap = min(a["cap"], target)
    days = max(30, r.paper_min_days)
    required = max(20, r.paper_min_closes)
    if a["dd"] >= min(.015, r.degrade_drawdown, r.max_drawdown) or act.halted:
        a["stop"] = "drawdown"
    elif a["coverage"] >= 2*DAY and a["triggers"] == 0:
        a["stop"] = "inactive"
    elif a["coverage"] >= DAY and a["closes"] >= 12 and a["net"] <= -.002:
        a["stop"] = "early_loss"
    elif a["coverage"] >= days*DAY or t-a["start"] >= (days+7)*DAY:
        a["stop"] = "review"
    if a["stop"] or cap <= 0:
        a["exit"] = a["stop"] or reason
    if act.qty*bid >= r.min_notional:
        a["peak_price"] = max(a["peak_price"], bid)
        net = (act.qty*bid - act.cost)/act.cost
        if net <= -.006 or net >= .013 or t-a["entered"] >= 90*MINUTE:
            a["exit"] = a["exit"] or "price_or_time"
        if net > .004 and bid < a["peak_price"]*.997:
            a["exit"] = a["exit"] or "trail"
    p = a["pending"]
    if p and (t-p["t"] > max(30000, r.latency_ms+20000) or
              (p["side"] > 0 and (a["exit"] or cap <= 0))):
        p = a["pending"] = None
    trade = None
    if p and observed >= p["t"] + r.latency_ms:
        buy = p["side"] > 0
        if buy:
            limit = act.equity(bid)*cap / (ask*(1+r.slippage_bps/10000)+r.tick)
            p["qty"] = min(p["qty"], max(0.,limit-act.qty))
        trade = fill(act,p,observed,bid,ask,q["aq"] if buy else q["bq"],r)
        a["pending"] = None
        if trade:
            a["fills"] += 1
            a["fees"] += trade["fee"]
            a["costs"] += trade["fee"] + abs(trade["price"]-mid)*trade["qty"]
            if buy:
                a["entered"], a["peak_price"] = observed, bid
            elif trade["pnl"] is not None:
                a["closes"] += 1
                a["wins"] += int(trade["pnl"] > 0)
                a["cooldown"] = t+15*MINUTE
            mark(a,act,bid,mid)
    invested = act.qty*bid >= r.min_notional and act.qty >= r.min_qty
    if not invested:
        a["exit"] = None
        a["entered"] = 0
    if a["exit"] and invested and not a["pending"]:
        a["pending"] = dict(t=t,side=-1,qty=act.qty,kind="market",reason=a["exit"])
    elif (not invested and not a["pending"] and not a["stop"] and cap > 0 and trigger
          and t >= a["cooldown"] and (ask-bid)/mid <= .0005):
        a["triggers"] += 1
        a["pending"] = dict(t=t,side=1,qty=step_floor(act.equity(bid)*cap/ask,r.step),
                            kind="market",reason=a["id"])
    a["account"] = asdict(act)
    if a["stop"] and not invested and not a["pending"]:
        if a["stop"] == "review":
            ok = (a["coverage"] >= days*DAY and a["closes"] >= required and
                  a["net"] > max(0.,a["hold"]) and a["stress"] > 0 and
                  a["dd"] < min(.015,r.degrade_drawdown,r.max_drawdown))
            a["stop"] = ("repeat" if a["phase"] == "explore" else "review_only") if ok else "insufficient"
        a["end"] = t
    return trade


def reset(s):
    s["breaks"] += 1
    s["samples"] = []
    s["tape_id"] = 0
    for a in s["active"]:
        a["last"] = 0
        a["pending"] = None


def observe(s, q, flow, t, r, vol=0.):
    mid = (q["bid"]+q["ask"])/2
    stamp = q["t"]
    if stamp <= s["last"] or q["u"] <= s["update"]:
        return []
    if not s["start"]:
        s["start"] = t
    if (not s["last"] or stamp-s["last"] > 20000 or not flow or not flow["n"]
        or flow["n"] != flow["hi"] - flow["lo"] + 1
        or (s["tape_id"] and flow["lo"] != s["tape_id"] + 1)
        or not 0 <= stamp-flow["tick"] <= r.max_age_s*1000):
        if s["last"]:
            reset(s)
    else:
        bids, asks = json.loads(q["levels"])
        b = sum(x[1] for x in bids)
        a = sum(x[1] for x in asks)
        if min(a,b,flow["vol"]) <= 0:
            reset(s)
        else:
            s["samples"] = (s["samples"]+[dict(**flow,mid=mid,prev=s["mid"],
                                bid5=b,ask5=a,front=bids[0][1]/b)])[-16:]
            s["observed"] += 1
            s["tape_id"] = flow["hi"]
    s["last"],s["update"],s["mid"] = stamp,q["u"],mid
    if not s["active"] and not s["archive"]:
        replenish(s,t,mid,r)
    flags,gates = features(s["samples"]) if len(s["samples"]) == 16 else ({},{})
    events = []
    for a in list(s["active"]):
        trigger = (flags.get(a["family"]) and gates.get(a["gate"]) and
                   len(s["samples"]) == 16 and a["start"] <= s["samples"][0]["tick"])
        f = advance(a,q,t,r,trigger,vol)
        if f:
            events.append(dict(**f,id=a["id"],phase=a["phase"]))
        if a.get("end"):
            s["archive"].append(summary(a))
            s["active"].remove(a)
            if a["stop"] == "repeat":
                s["active"].append(ticket(a["family"],a["gate"],t,mid,a["cap"],"confirm"))
    replenish(s,t,mid,r)
    s["recent"] = (s["recent"]+events)[-32:]
    return events


def view(s):
    return dict(schema=1, since=s["start"], book=s["last"], observed=s["observed"],
                registered=s["rounds"], breaks=s["breaks"], warm=len(s["samples"]),
                active=[summary(a) for a in s["active"]], completed=len(s["archive"]),
                archive=s["archive"][-16:], recent=s["recent"])


def publish(db,s):
    db.set(KEY,s)
    db.set(VIEW,view(s))


def interrupt(db):
    s = db.get(KEY)
    if s and (s["samples"] or any(a["pending"] for a in s["active"])):
        reset(s)
        with db.tx():
            publish(db,s)


def poll(db,r,boot,clock=now_ms):
    # Use only a new observation made by this boot. Never replay the queue after downtime.
    q = db.row("SELECT * FROM books ORDER BY t DESC LIMIT 1")
    if not q or q["t"] < boot:
        return
    t = clock()
    if (db.get("kill",False) or not db.get("market_ready",False) or
        not db.get("filters_ready",False) or db.get("stream",{}).get("state") != "connected"):
        interrupt(db)
        return
    s = db.get(KEY)
    if s is None:
        s = initialise()
    if q["t"] <= s["last"] or q["u"] <= s["update"]:
        return
    if not 0 <= t-q["t"] <= r.max_age_s*1000:
        interrupt(db)
        return
    if not (0 < q["bid"] < q["ask"] and min(q["aq"],q["bq"]) > 0):
        interrupt(db)
        return
    # A restart or control change invalidates in-flight orders and cached observations.
    terms = [r.taker_bps,r.slippage_bps,r.participation,r.latency_ms,r.max_position]
    if s["last"] and (s.get("boot") != boot or s.get("terms") != terms):
        reset(s)
        # Establish a new baseline before computing deltas across live observations.
        s["last"] = 0
    s["boot"],s["terms"] = boot,terms
    flow = db.row("""SELECT count(*) AS n, sum(qty) AS vol, sum(qty*price) AS dollars,
                    sum(CASE WHEN buyer_maker=0 THEN qty ELSE 0 END) AS buy,
                    max(t) AS tick,min(id) AS lo,max(id) AS hi FROM tape WHERE t>? AND t<=?""",
                  (max(s["last"],q["t"]-20000),q["t"]))
    prices = db.rows("SELECT c FROM candles WHERE tf='1h' AND t<=? ORDER BY t DESC LIMIT 25",
                     (q["t"]-HOUR,))
    if len(prices)<25:
        return
    returns = [x["c"]/y["c"]-1 for x,y in zip(prices,prices[1:])]
    avg = sum(returns)/len(returns)
    vol = math.sqrt(sum((x-avg)**2 for x in returns)/(len(returns)-1))
    t = clock()
    if not 0 <= t-q["t"] <= r.max_age_s*1000:
        return
    before = s["rounds"],len(s["archive"])
    events = observe(s,q,flow,t,r,vol)
    log = t>=s["next_log"] or before != (s["rounds"],len(s["archive"]))
    if log:
        s["next_log"] = t + (MINUTE if t-s["start"] < 5*MINUTE else 5*MINUTE)
    with db.tx():
        if db.get("kill",False) or not db.get("market_ready",False):
            return
        publish(db,s)
        for f in events:
            db.set(KEY+"/fill/"+f["id"]+"/"+str(f["t"]),f)
    if log:
        status = {k:v for k,v in view(s).items() if k not in ("recent","archive","active")}
        status["active"] = [{k:a[k] for k in ("id","phase","triggers","fills","closes","net","dd")} for a in s["active"]]
        print("FORWARD_STATUS",enc(status),flush=True)
    for f in events:
        print("FORWARD_FILL",enc(f),flush=True)
    return view(s)
