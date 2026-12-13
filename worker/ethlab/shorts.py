"""Separate synthetic ETH shorts priced from spot only. No borrowing or order API."""
import math
from .config import DAY, MINUTE, SEED_CASH
from .db import enc, now_ms
from .execution import step_floor
from . import coverage

KEY = "synthetic_short/v1"
# Different mechanisms and lookbacks. Do not pick winners from the same observations.
FIRST = [0,25,51,77,8,39,66,95]


def slot(i,t,mid,r):
    return dict(id="short/"+coverage.name(i,-1),rule=i,start=t,base=mid,cap=min(.10,r.max_position),
                coverage=0,entered=0,cooldown=0,pending=None,exit=None,stop=None,qty=0.,
                opening=0.,balance=SEED_CASH,peak=SEED_CASH,dd=0.,best=0.,fees=0.,
                costs=0.,net=0.,stress=0.,hold=0.,triggers=0,fills=0,closes=0,wins=0)


def replenish(s,t,mid,r):
    if s.get("day")!=t//DAY:
        s.update(day=t//DAY,added=0)
    used = s["archive"]+s["active"]
    families = len(coverage.PATTERNS)
    for i in FIRST+list(range(coverage.SIZE)):
        if len(s["active"])>=min(8,r.max_active) or s["added"]>=min(8,r.trials_per_day):
            break
        if any(i==a["rule"] for a in used) or any(i%families==a["rule"]%families for a in s["active"]):
            continue
        if sum(a["net"]<0 and a["rule"]%families==i%families for a in s["archive"])>=2:
            continue
        s["active"].append(slot(i,t,mid,r))
        s["added"]+=1


def mark(a,q,r):
    # balance contains collateral and realised P&L only. Sale proceeds cannot be reinvested.
    equity = a["balance"]+a["qty"]*(a["opening"]-coverage.reference(q,1,r))
    a["peak"]=max(a["peak"],equity)
    a["dd"]=max(a["dd"],1-equity/a["peak"])
    a["net"]=equity/SEED_CASH-1
    a["stress"]=a["net"]-(a["costs"]+a["qty"]*(coverage.reference(q,1,r,True)-coverage.reference(q,1,r)))/SEED_CASH
    a["hold"]=a["cap"]*(1-(q["bid"]+q["ask"])/2/a["base"])
    return equity


def execute(a,q,t,r,entry,signal,reason):
    side = -1 if entry else 1
    size = q["bq"] if entry else q["aq"]
    px = q["bid"] if entry else q["ask"]
    ticks = px*(1+side*r.slippage_bps/10000)/r.tick
    px = (math.floor(ticks) if entry else math.ceil(ticks))*r.tick
    cap = min(a["cap"],r.max_position)
    wanted = a["balance"]*cap/q["ask"] if entry else a["qty"]
    qty = step_floor(min(wanted,size*r.participation,r.max_qty),r.step)
    # Use the same half-step tolerance as the final settlement below. A sum
    # of previous partial covers can leave 35 lots stored as 35.0000000000006.
    remainder = a["qty"] - qty
    if not entry and qty>0 and remainder>=r.step/2 and (
            remainder<r.min_qty or remainder*px<r.min_notional):
        # Preserve a tradable residual on a real partial cover.
        qty=step_floor(max(0.,a["qty"]-max(r.min_qty,r.min_notional/px)-r.step),r.step)
    if qty<r.min_qty or qty*px<r.min_notional*(1.1 if entry else 1):
        return
    fee = qty*px*r.taker_bps/10000
    a["fees"]+=fee
    a["costs"]+=fee+qty*abs(px-(q["ask"]+q["bid"])/2)
    a["fills"]+=1
    closed=None
    if entry:
        a.update(qty=qty,before_qty=qty,opening=px,entered=q["t"],before=a["balance"],best=0.)
        a["balance"]-=fee
    else:
        a["balance"]+=qty*(a["opening"]-px)-fee
        a["qty"]=max(0.,a["qty"]-qty)
        if a["qty"]<r.step/2:
            closed=a["balance"]-a["before"]
            a.update(qty=0.,opening=0.,entered=0,exit=None,cooldown=t+15*MINUTE)
            a["wins"]+=int(closed>0)
            a["closes"]+=1
    return dict(id=a["id"],side="sell short" if entry else "buy to cover",signal_t=signal,t=q["t"],
                price=px,qty=qty,fee=fee,pnl=closed,reason=reason)


def advance(a,q,t,r,hit,vol):
    equity=mark(a,q,r)
    if a.get("day")!=t//DAY:
        a.update(day=t//DAY,day_open=equity,blocked=False)
    if equity<=a["day_open"]*(1-r.daily_loss):
        a["blocked"]=True
    if a["dd"]>=min(.015,r.max_drawdown,r.degrade_drawdown):
        a["stop"]="drawdown"
    elif a["coverage"]>=2*DAY and not a["triggers"]:
        a["stop"]="inactive"
    elif a["coverage"]>=DAY and a["closes"]>=12 and a["net"]<=-.002:
        a["stop"]="early_loss"
    elif a["coverage"]>=max(r.paper_min_days,30)*DAY or t-a["start"]>=(max(r.paper_min_days,30)+7)*DAY:
        a["stop"]="review_only"
    block=a["blocked"] or a["stop"] or vol>r.vol_ceiling
    if a["qty"]:
        gain=(equity-a["before"])/(a["opening"]*a["before_qty"])
        a["best"]=max(gain,a["best"])
        if block:
            a["exit"]=a["stop"] or "risk"
        elif gain<=-.006 or gain>=.013 or t-a["entered"]>=90*MINUTE:
            a["exit"]=a["exit"] or "price_or_time"
        elif a["best"]>=.004 and gain<=a["best"]-.003:
            a["exit"]=a["exit"] or "trail"
    event=None
    p=a["pending"]
    if p and ((block and p["entry"]) or t-p["t"]>r.latency_ms+30000):
        a["pending"]=None
    elif p and q["t"]>=p["t"]+r.latency_ms:
        event=execute(a,q,t,r,p["entry"],p["t"],p["why"])
        a["pending"]=None
        mark(a,q,r)
    if a["qty"] and a["exit"] and not a["pending"]:
        a["pending"]=dict(t=t,entry=False,why=a["exit"])
    elif not a["qty"] and not block and hit and not a["pending"] and t>=a["cooldown"] and q["ask"]/q["bid"]<=1.0005:
        a["triggers"]+=1
        a["pending"]=dict(t=t,entry=True,why="signal")
    return event


def summary(s):
    def compact(a):
        return {k:a[k] for k in ("id","start","qty","dd","fees","net","hold","stress","fills","closes","triggers","stop")}
    return dict(asof=s["last"],source="synthetic_spot",funding=None,borrow=None,
                active=[compact(a) for a in s["active"]],archive=[compact(a) for a in s["archive"][-12:]],
                recent=s["recent"])


def poll(db,book,r,boot,clock=now_ms):
    q=db.row("SELECT * FROM books WHERE t=?",(book,))
    if (not q or book<boot or not 0<q["bid"]<q["ask"] or min(q["bq"],q["aq"])<=0
        or db.get("kill",False) or not db.get("market_ready",False)):
        return
    s=db.get(KEY) or dict(last=0,active=[],archive=[],recent=[],next_log=0)
    if book<=s["last"]:
        return
    v=db.get(KEY+"/signals") or dict(coverage.empty(clock()),side=-1)
    bars=[]
    if book//MINUTE*MINUTE>v["decision"]:
        bars=db.rows("""SELECT t,o,h,l,c,v,q,n FROM candles WHERE tf='1m' AND t<=?
                        ORDER BY t DESC LIMIT 241""",(book-MINUTE,))[::-1]
    closes=db.rows("SELECT c FROM candles WHERE tf='1h' AND t<=? ORDER BY t DESC LIMIT 25",(book-60*MINUTE,))
    if len(closes)<25:
        return
    moves=[x["c"]/y["c"]-1 for x,y in zip(closes,closes[1:])]
    avg=sum(moves)/len(moves)
    vol=math.sqrt(sum((x-avg)**2 for x in moves)/(len(moves)-1))
    t=clock()
    last=v["decision"]
    pending=bool(v["pending"])
    if not coverage.process(v,q,t,r,bars,boot):
        return
    changed=last!=v["decision"]
    hits=set(v["chosen"]) if changed else set()
    events=[]
    mid=(q["ask"]+q["bid"])/2
    replenish(s,t,mid,r)
    terms=[r.latency_ms,r.taker_bps,r.slippage_bps,r.tick,r.step]
    for a in list(s["active"]):
        if s.get("boot")!=boot or book-s["last"]>20000 or s.get("terms")!=terms:
            a["pending"]=None
        elif a["start"]<=s["last"]:
            a["coverage"]+=book-s["last"]
        f=advance(a,q,t,r,a["rule"] in hits,vol)
        if f:
            events.append(f)
        if a["stop"] and not a["qty"]:
            a["end"]=t
            s["archive"].append(a)
            s["active"].remove(a)
    s.update(last=book,boot=boot,terms=terms,recent=(s["recent"]+events)[-32:])
    info=coverage.report(v)
    v_changed=changed or pending or v["recent"] and v["recent"][-1]["t"]==book
    log=t>=s["next_log"] or changed and t-v["start"]<5*MINUTE
    if log:
        s["next_log"]=t+3*MINUTE
    persist_signals=v_changed or log or v["skipped"]!=s.get("skips",0)
    s["skips"]=v["skipped"]
    with db.tx():
        if db.get("kill",False) or not db.get("market_ready",False):
            return
        db.set(KEY,s)
        db.set(KEY+"/view",summary(s))
        if persist_signals:
            db.set(KEY+"/signals",v)
            db.set(KEY+"/survey",info)
        for f in events:
            db.set(KEY+"/fill/"+f["id"]+"/"+str(book),f)
    if log:
        print("SHORT_SURVEY",enc(dict(book=book,accounts=len(s["active"]),tested=info["tested"],
              triggered=info["triggered"],tracking=info["tracking"],settled=info["settled"],
              fills=sum(a["fills"] for a in s["active"]),open=sum(bool(a["qty"]) for a in s["active"]))),flush=True)
    for f in events:
        print("SHORT_FILL",enc(f),flush=True)
    return summary(s)
