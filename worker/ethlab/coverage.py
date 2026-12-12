"""Prospective signal survey, separate from fills, accounts and validation trials."""
import json
import math
from .config import MINUTE, DAY
from .db import enc, now_ms

KEY = "survey/v1"
WINDOWS = (5, 15, 60, 240)
EXITS = (5, 30, 90, 240)
PATTERNS = (
    "range_escape", "failed_low", "squeeze_release", "shallow_retest",
    "waterfall_repair", "second_floor", "wide_rejection", "inside_lift",
    "vwap_cross", "high_volume_floor", "volume_drought", "seller_fatigue",
    "upside_efficiency", "volume_divergence", "trade_burst", "whale_shift",
    "small_trade_drift", "turnover_flip", "depth_defense", "offer_clearance",
    "spread_repair", "counterflow", "step_reversal", "quiet_uptrend",
)
SIZE = len(PATTERNS)*len(WINDOWS)
CONTROL = SIZE
TOLERANCE = 30_000


SHORT_PATTERNS = (
    "range_breakdown", "failed_high", "squeeze_drop", "ceiling_retest",
    "rally_failure", "lower_ceiling", "upper_rejection", "inside_drop",
    "vwap_loss", "high_volume_ceiling", "dry_bounce", "buyer_fatigue",
    "downside_efficiency", "distribution", "selling_burst", "large_seller",
    "small_sale_drift", "turnover_reversal", "ask_defense", "bid_clearance",
    "spread_fade", "bid_absorption", "step_decline", "quiet_downtrend",
)


def indicators(bars, q, previous, side=1):
    """Use a closed minute against a strictly earlier window plus an observed book."""
    if side == -1:
        # Reflect price geometry only. Real volumes, turnover and trade counts stay positive.
        bars = [dict(b,o=-b["o"],c=-b["c"],h=-b["l"],l=-b["h"]) for b in bars]
    x, prior = bars[-1], bars[:-1]
    half = len(prior)//2
    old, new = prior[:half], prior[half:]
    c, o, h, l = (x[k] for k in ("c","o","h","l"))
    def mean(a, key):
        return sum(z[key] for z in a)/len(a)
    def spread(a):
        return max(z["h"] for z in a) - min(z["l"] for z in a)
    high = max(z["h"] for z in prior)
    low = min(z["l"] for z in prior)
    last = prior[-1]["c"]
    mid = (high+low)/2
    span = max(high-low, 1e-9)
    vwap = side*sum(z["q"] for z in prior)/max(1e-12,sum(z["v"] for z in prior))
    size = sum(z["q"] for z in prior)/max(1,sum(z["n"] for z in prior))
    ticket = x["q"]/max(1,x["n"])
    n, v = mean(prior,"n"),mean(prior,"q")
    radius = sum(z["h"]-z["l"] for z in prior)/len(prior)
    up = c > o
    path = sum(abs(z["c"]-z["o"]) for z in prior)
    drift = last-prior[0]["o"]
    rank = (c-low)/span
    impulse = (c-o)/max(radius,1e-9)
    large = max(prior,key=lambda z:z["q"])
    pivot = (large["h"]+large["l"])/2
    flags = (
        c>high and x["q"]>v,
        l<low<c and up and c-l>0.6*(h-l),
        spread(new)<0.65*spread(old) and c>max(z["h"] for z in new) and up,
        drift>0 and l<=mid<c and last>mid and rank<.9,
        drift < -.55*span and impulse>.35 and x["n"]>n,
        min(z["l"] for z in new) > min(z["l"] for z in old) and rank<.4 and up,
        min(o,c)-l > max(.8*radius,2*abs(c-o)) and rank<.6,
        h<high and l>low and last<mid<c and x["n"]<n,
        last<=vwap<c and x["q"]>v,
        large["q"]>1.5*v and l<=pivot<c and last>=pivot and up,
        mean(new,"q")<.65*mean(old,"q") and x["q"]>v and c>last,
        drift<0 and mean(new,"n")<mean(old,"n") and l>=low and impulse>.2,
        drift>.5*path and last>vwap and -.35<impulse<0 and c>vwap,
        mean(new,"c")<mean(old,"c") and mean(new,"q")>1.35*mean(old,"q") and c>last,
        x["n"]>2*n and up and rank>.65,
        ticket>1.8*size and x["n"]<n and c>last,
        ticket<.65*size and x["n"]>n and up and drift>0,
        mean(old,"q")>mean(new,"q") and x["q"]>1.5*v and last<mid and up,
        q["share"]>.63 and rank<.35 and l>=low,
        q["share"]>.55 and c>vwap and previous is not None and q["asks"]<.5*previous["asks"] and drift>0,
        previous is not None and q["width"]<.8*previous["width"] and rank<.5 and up,
        q["share"]<.38 and impulse>.35 and c>vwap,
        mean(old,"c")>mean(new,"c") and prior[-2]["c"]<last<c and c<vwap,
        mean(new,"c")>mean(old,"c") and 0<impulse<.45 and x["q"]<.8*v and rank>.7,
    )
    assert len(flags)==len(PATTERNS)
    return flags


def classify(bars):
    latest = bars[-16:]
    move = latest[-1]["c"]/latest[0]["o"]-1
    travel = sum(abs(z["c"]/z["o"]-1) for z in latest)
    if travel>.035:
        return "turbulent"
    if abs(move)<max(.001, .35*travel):
        return "range"
    return "up" if move>0 else "down"


def scan(bars, q, prev, side=1):
    chosen, widths = [], []
    for j, w in enumerate(WINDOWS):
        if len(bars)<w+1:
            continue
        sample = bars[-w-1:]
        if any(b["t"]-a["t"]!=MINUTE for a,b in zip(sample,sample[1:])):
            continue
        widths.append(w)
        chosen.extend(j*len(PATTERNS)+i for i,v in enumerate(indicators(sample,q,prev,side)) if v)
    return widths, chosen


def empty(t):
    return dict(start=t, last=0, decision=0, prev=None, pending=None, due=[], rows={},
                counts=[0]*SIZE, regimes={}, scanned=0, distinct=0, skipped=0, windows=[],
                next_log=0, settled=0, recent=[])


def quote_info(q,side=1):
    b,a = (sum(v[1] for v in levels) for levels in json.loads(q["levels"]))
    if side==-1:
        a,b=b,a
    return dict(asks=a,share=b/max(a+b,1e-12),width=q["ask"]-q["bid"])


def reference(q, side, r, stress=False):
    factor = 2 if stress else 1
    px = q["ask"] if side==1 else q["bid"]
    slip = factor*r.slippage_bps/10000
    ticks = px*(1+side*slip)/r.tick
    gross = (math.ceil(ticks) if side==1 else math.floor(ticks))*r.tick
    return gross*(1+side*factor*r.taker_bps/10000)


def name(i,side=1):
    patterns = SHORT_PATTERNS if side==-1 else PATTERNS
    return "time_control" if i==CONTROL else f"{patterns[i%len(PATTERNS)]}/{WINDOWS[i//len(PATTERNS)]}m"


def record(s, batch, q, r):
    horizon = batch["h"]
    side = s.get("side",1)
    net = side*(reference(q,-side,r)/batch["price"]-1)
    stress = side*(reference(q,-side,r,True)/batch["stress"]-1)
    for i in batch["ids"]:
        k = str(i*len(EXITS)+EXITS.index(horizon))
        # Distinct observation counts. Positive short runs never promote an account.
        row = s["rows"].setdefault(k,dict(n=0,total=0.,stress=0.,wins=0,first=batch["t"],
                                       worst=0.,state="sample",regimes={}))
        row["n"] += 1
        row["total"] += net
        row["stress"] += stress
        row["wins"] += int(net>0)
        row["worst"] = min(net,row["worst"]) if row["n"]>1 else net
        tag = row["regimes"].setdefault(batch["regime"],[0,0.])
        tag[0] += 1
        tag[1] += net
        if (i!=CONTROL and row["n"]>=30 and q["t"]-row["first"]>=7*DAY
                and row["state"]=="sample"):
            row["state"] = "retired" if row["total"]<=0 or row["stress"]<=0 else "observe"
        if i!=CONTROL:
            s["settled"] += 1
    s["recent"] = (s["recent"]+[dict(t=q["t"],h=horizon,entry=batch["t"],net=net,
                                     ids=batch["ids"],regime=batch["regime"])])[-12:]


def process(s,q,t,r,bars,boot):
    """Resolve old events before registering signals. Only post-decision quotes can enter."""
    side = s.get("side",1)
    stamp = q["t"]
    if stamp<=s["last"] or not 0<=t-stamp<=r.max_age_s*1000:
        return False
    terms = [r.taker_bps,r.slippage_bps,r.tick,r.latency_ms]
    if s.get("terms",terms)!=terms:
        s["skipped"] += len(s["due"])
        s["due"] = []
        s["pending"] = None
    if s.get("boot",boot)!=boot or stamp-s["last"]>2*MINUTE:
        s["prev"] = None
        if s["pending"]:
            s["skipped"] += 1
            s["pending"] = None
    s.update(terms=terms,boot=boot,last=stamp)
    future = []
    for b in s["due"]:
        wait = stamp-b["t"]-b["h"]*MINUTE
        if wait<0:
            future.append(b)
        elif wait>TOLERANCE:
            s["skipped"] += 1
        else:
            record(s,b,q,r)
    s["due"] = future
    p = s["pending"]
    if p and stamp>=p["time"]+r.latency_ms:
        if stamp-p["time"]<=r.latency_ms+TOLERANCE:
            for h,ids in p["groups"]:
                s["due"].append(dict(t=stamp,h=h,ids=ids,regime=p["regime"],
                                     price=reference(q,side,r),stress=reference(q,side,r,True)))
        else:
            s["skipped"] += 1
        s["pending"] = None
    if not bars or s["pending"]:
        return True
    end = bars[-1]["t"]+MINUTE
    if end<=s["decision"] or not 0<=stamp-end<MINUTE:
        return True
    info = quote_info(q,side)
    prev = s["prev"] if end-s["decision"]==MINUTE else None
    widths,chosen = scan(bars,info,prev,side)
    if not widths:
        return True
    regime = classify(bars[-widths[-1]-1:])
    s.update(prev=info,decision=end,windows=widths,regime=regime)
    s["chosen"] = chosen
    s["scanned"] += 1
    s["regimes"][regime] = s["regimes"].get(regime,0)+1
    s["distinct"] += int(bool(chosen))
    for i in chosen:
        s["counts"][i] += 1
    groups = []
    for j,h in enumerate(EXITS):
        occupied = {i for b in s["due"] if b["h"]==h for i in b["ids"]}
        available = [i for i in chosen+[CONTROL] if i not in occupied and
                     s["rows"].get(str(i*len(EXITS)+j),{}).get("state")!="retired"]
        if available:
            groups.append([h,available])
    if groups:
        s["pending"] = dict(time=t,groups=groups,regime=regime)
    return True


def report(s):
    side = s.get("side",1)
    active = {i for b in s["due"] for i in b["ids"] if i!=CONTROL}
    rows = []
    for k,v in s["rows"].items():
        i,j = divmod(int(k),len(EXITS))
        rows.append([name(i,side),EXITS[j],v["n"],v["total"]/v["n"],v["stress"]/v["n"],
                     v["wins"]/v["n"],v["worst"],v["state"]])
    rows.sort(key=lambda v:(v[0]!="time_control",-v[2],v[0],v[1]))
    return dict(start=s["start"],asof=s["last"],minutes=s["scanned"],regimes=s["regimes"],
                regime=s.get("regime"),variants=SIZE,patterns=len(PATTERNS),windows=s["windows"],
                tested=len(s["windows"])*len(PATTERNS),horizons=list(EXITS),skipped=s["skipped"],
                triggered=sum(n>0 for n in s["counts"]),signal_minutes=s["distinct"],
                tracking=len(active),settled=s["settled"],rows=rows,
                signals=[[name(i,side),n] for i,n in enumerate(s["counts"]) if n])


def poll(db,book,r,boot,clock=now_ms):
    q = db.row("SELECT * FROM books WHERE t=?",(book,))
    if not q or book<boot or not 0<q["bid"]<q["ask"] or min(q["bq"],q["aq"])<=0:
        return
    s = db.get(KEY) or empty(clock())
    bars = []
    if book//MINUTE*MINUTE > s["decision"]:
        bars = db.rows("""SELECT t,o,h,l,c,v,q,n FROM candles WHERE tf='1m' AND t<=?
                          ORDER BY t DESC LIMIT 241""",(book-MINUTE,))[::-1]
    # Idle observations need no snapshot rewrite. Pending and due quotes still use book time.
    if (not bars and not s["pending"] and s.get("boot")==boot and
        not any(book>=b["t"]+b["h"]*MINUTE for b in s["due"])):
        return
    t = clock()
    if not process(s,q,t,r,bars,boot):
        return
    view = report(s)
    log = t>=s["next_log"]
    if log:
        s["next_log"] = t+(MINUTE if t-s["start"]<8*MINUTE else 5*MINUTE)
    with db.tx():
        if db.get("kill",False) or not db.get("market_ready",False):
            return
        db.set(KEY,s)
        db.set(KEY+"/view",view)
    if log:
        print("SIGNAL_SURVEY",enc({k:v for k,v in view.items() if k not in ("rows","signals")}),flush=True)
    return view
