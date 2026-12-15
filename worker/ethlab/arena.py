import json
import math
from .config import DAY,MINUTE,SEED_CASH
from .db import enc
from .execution import Account,fill,plan,stats
from .market import df
from .research import BASE,FLOW_STUDIES,SLOW_STUDIES,HOUR,WARM,causal
from .flow import event
from .strategy import SLOW_HOURS, Spec, slow_event

DIAGNOSTICS = {"wick_transfer-4775157e13c0", "thin_retest-e1f0f03eea13"} | {s.id for s in SLOW_STUDIES}

def start_diagnostics(db,t):
    """One prospective execution observation per frozen spec, including across restarts."""
    opened=(t//HOUR+1)*HOUR
    with db.tx():
        for spec in FLOW_STUDIES + SLOW_STUDIES:
            if spec.id not in DIAGNOSTICS: continue
            ident="diagnostic/"+spec.id
            db.sql("INSERT INTO versions VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                   (ident,t,enc(spec.payload()),spec.id,"execution_diagnostic"))
            db.sql("INSERT INTO accounts VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                   (ident,"diagnostic",t if spec.family in SLOW_HOURS else opened,enc(Account().__dict__)))
    diagnostic_report(db,t)

def diagnostic_report(db,t):
    for row in db.rows("SELECT id,role,opened FROM accounts WHERE role IN ('diagnostic','diagnostic_done')"):
        ident=row["id"]
        marks=db.row("SELECT min(t) AS first_t,max(t) AS last_t,count(*) AS minutes,max(dd) AS dd FROM marks WHERE version=?",(ident,))
        start,end=marks["first_t"],marks["last_t"]
        result={**row,**marks,"as_of":t,"expires":row["opened"]+30*DAY,"qualifying":False}
        if end is not None:
            value=db.val("SELECT equity FROM marks WHERE version=? AND t=?",(ident,end))
            eth=[db.val("SELECT equity FROM marks WHERE version=? AND t=?",(BASE[1].id,stamp)) for stamp in (start,end)]
            fills=db.row("SELECT count(pnl) AS closes,coalesce(sum(fee),0) AS fees FROM fills WHERE version=?",(ident,))
            result.update(**fills,net=value/SEED_CASH-1,usdt=0.,eth=eth[1]/eth[0]-1 if all(eth) else None)
        print("DIAGNOSTIC_REVIEW",enc(result),flush=True)

def diagnostic_target(db,row,s,a,bars,latest,t,mid,r):
    """Only a new, timely event may start a position. Persist its expiry atomically."""
    if t>=row["opened"]+30*DAY or a.equity(mid)<=a.peak*(1-r.degrade_drawdown):
        a.halted=True
    if a.halted: return 0.
    invested=a.qty*mid>=r.min_notional
    if a.last_signal==latest: return float(invested)
    key="expiry/"+row["id"]
    slow = s.family in SLOW_HOURS
    # A slow study marks cash from registration and can only act on a later close.
    eligible = latest+HOUR>row["opened"] if slow else latest>=row["opened"]
    if eligible and 0<=t-latest-HOUR<=2*MINUTE:
        tail=bars.iloc[bars.t.diff().ne(HOUR).to_numpy().nonzero()[0][-1]:]
        trigger = slow_event(tail,s) if slow else event(tail,s.family)
        if bool(trigger.iloc[-1]):
            db.set(key,latest+s.fast*HOUR)
            return 1.
    return float(invested and latest<db.get(key,0))

def quote(t,data):
    bids,asks=data["bids"],data["asks"]
    levels=[[(float(p),float(q)) for p,q in side[:5]] for side in (bids,asks)]
    if any(not side or any(not math.isfinite(p+q) or p<=0 or q<0 for p,q in side) for side in levels):
        raise ValueError("Invalid depth")
    b,a=levels
    if b[0][0]>=a[0][0] or b!=sorted(b,reverse=True) or a!=sorted(a):
        raise ValueError("Crossed or unordered book")
    return dict(t=t,u=int(data["lastUpdateId"]),bid=b[0][0],ask=a[0][0],bq=b[0][1],aq=a[0][1],levels=levels)

def portfolio_metrics(db,ident,a=0,b=2**62,*,report_period=False):
    marks=db.rows("SELECT t,equity,eth,usdt,dd FROM marks WHERE version=? AND t>=? AND t<? ORDER BY t",(ident,a,b))
    fills=db.rows("SELECT * FROM fills WHERE version=? AND t>=? AND t<? ORDER BY t",(ident,a,b))
    if not marks: return {},[]
    initial=db.val("SELECT equity FROM marks WHERE version=? AND t<? ORDER BY t DESC LIMIT 1",(ident,a)) or 10000
    m=stats([v["t"] for v in marks],[v["equity"] for v in marks],[v["eth"]>0 for v in marks],fills,initial)
    m.pop("daily_returns",None)
    # Stored intraminute lows use the account's lifetime high. That peak may
    # predate the report, so retain it separately from period-close drawdown.
    from_peak=max(v["dd"] for v in marks)
    if report_period:
        m["drawdown_from_account_peak"]=from_peak
    else:
        m["drawdown"]=max(m["drawdown"],from_peak)
    m["observed_minutes"]=len(marks)
    m["observed_days"]=len({row["t"]//DAY for row in marks})
    stride=max(1,len(marks)//140)
    selected=marks[::stride]
    if selected[-1]!=marks[-1]: selected.append(marks[-1])
    return m,[[v["t"],v["equity"]] for v in selected]

def cancel_pending(db,ident,a):
    db.sql("UPDATE signals SET status='cancelled' WHERE version=? AND t=?",(ident,a.pending["t"]))
    a.pending=None
    db.sql("UPDATE accounts SET state=? WHERE id=?",(enc(a.__dict__),ident))


def stream_boundary(db,state,t):
    """Invalidate unfilled quantities before REST backfill or a new websocket."""
    with db.tx():
        db.set("market_ready",False)
        db.set("stream",dict(state=state,t=t))
        cancelled=0
        for row in db.rows("SELECT id,state FROM accounts ORDER BY id"+(" FOR UPDATE" if db.pg else "")):
            account=Account(**json.loads(row["state"]))
            if account.pending:
                cancel_pending(db,row["id"],account)
                cancelled+=1
        if cancelled:
            db.event("order_cancel",f"Stream boundary: cancelled {cancelled} outstanding paper orders",t)


class Arena:
    def __init__(self):
        self.key=None; self.bars=None; self.targets={}; self.last=0

    def on_book(self,db,book,r,now,fresh_trade):
        t=book["t"]; mid=(book["ask"]+book["bid"])/2
        new=db.get("last_book")
        if new and book["u"]<=new["u"]: return
        gap=new is None or not 0 <= t-new["t"] <= r.max_age_s*1000
        clean_book={k:v for k,v in book.items() if k!="levels"}
        blocked=db.get("kill",False) or now-t>r.max_age_s*1000 or now<t or not fresh_trade or not db.get("filters_ready",False)
        latest=db.val("SELECT MAX(t) FROM candles WHERE tf='1h' AND t+?<=?",(HOUR,now))
        if latest is None or now-latest-HOUR>HOUR+r.max_age_s*1000: blocked=True
        if self.key!=latest and latest is not None:
            self.bars=df(db.rows("SELECT t,o,h,l,c,v,q,n FROM (SELECT t,o,h,l,c,v,q,n FROM candles WHERE tf='1h' AND t<=? ORDER BY t DESC LIMIT ?) AS sample ORDER BY t",(latest,WARM+8)))
            features=db.rows("SELECT t,sum_imb/n AS imb FROM book_features WHERE t>=? AND t<=? AND n>=30",(latest-WARM*HOUR,latest))
            self.bars["imb"]=self.bars.t.map({v["t"]:v["imb"] for v in features})
            self.key=latest;self.targets={}
        vol=0. if self.bars is None or len(self.bars)<24 else float(self.bars.c.pct_change().tail(24).std())
        with db.tx():
            db.set("last_book",clean_book)
            if t-self.last>=10000:
                db.sql("INSERT INTO books VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                       (t,book["u"],book["bid"],book["ask"],book["bq"],book["aq"],enc(book["levels"])))
                bid_depth=sum(x[1] for x in book["levels"][0]);ask_depth=sum(x[1] for x in book["levels"][1])
                if bid_depth+ask_depth>0:
                    imb=(bid_depth-ask_depth)/(bid_depth+ask_depth)
                    db.sql("INSERT INTO book_features VALUES (?,1,?) ON CONFLICT(t) DO UPDATE SET n=book_features.n+1,sum_imb=book_features.sum_imb+excluded.sum_imb",(t//HOUR*HOUR,imb))
                self.last=t
            for row in db.rows("SELECT a.*,v.spec FROM accounts a JOIN versions v ON v.id=a.id ORDER BY a.id"+(" FOR UPDATE OF a" if db.pg else "")):
                diagnostic=row["id"].startswith("diagnostic/")
                if diagnostic and (row["role"]!="diagnostic" or t<row["opened"]): continue
                spec=Spec(**json.loads(row["spec"])); a=Account(**json.loads(row["state"]))
                if a.pending and (gap or blocked or row["role"]=="retired"):
                    cancel_pending(db,row["id"],a)
                if blocked or row["role"]=="retired":
                    # Neither a stale mark nor a paused account contributes coverage.
                    continue
                else:
                    if diagnostic:
                        target=diagnostic_target(db,row,spec,a,self.bars,latest,t,mid,r)
                    else:
                        if spec.id not in self.targets:
                            self.targets[spec.id]=float(causal(self.bars,spec).iloc[-1])
                        target=self.targets[spec.id]
                    raw_reference=row["role"]=="reference" and spec.family in ("cash","hold")
                    goal,reason=(target,"strategy allocation") if raw_reference else a.risk(t,mid,vol,r,target)
                    if diagnostic and a.halted:
                        reason="diagnostic expiry" if t>=row["opened"]+30*DAY else "diagnostic drawdown"
                    self.process(db,row["id"],spec,a,goal,reason,latest,book,r)
                value=a.equity(mid);a.peak=max(a.peak,value)
                role="retired" if row["role"]=="winding_down" and a.qty*mid<r.min_notional else row["role"]
                if diagnostic and a.halted and a.qty*mid<r.min_notional and a.pending is None:
                    role="diagnostic_done"
                db.sql("UPDATE accounts SET state=?,role=? WHERE id=?",(enc(a.__dict__),role,row["id"]))
                bar=t//MINUTE*MINUTE
                db.sql("INSERT INTO marks VALUES (?,?,?,?,?,?) ON CONFLICT(version,t) DO UPDATE SET equity=excluded.equity,eth=excluded.eth,usdt=excluded.usdt,dd=CASE WHEN marks.dd>excluded.dd THEN marks.dd ELSE excluded.dd END",
                       (row["id"],bar,value,a.qty,a.cash,1-value/a.peak))
            db.set("market_ready",not blocked)

    @staticmethod
    def process(db,ident,s,a,goal,reason,latest,b,r):
        t=b["t"]; mid=(b["bid"]+b["ask"])/2
        if a.pending and (t-a.pending["t"]>MINUTE or
                          (reason!="strategy allocation" and
                           (a.pending["side"]>0 or a.pending["kind"]=="limit"))):
            db.sql("UPDATE signals SET status='expired' WHERE version=? AND t=?",(ident,a.pending["t"]))
            a.pending=None
        if a.pending:
            p=a.pending
            # A passive buy must trade through its bid. A sell must trade through its ask.
            size=b["aq"] if p["side"]>0 else b["bq"]
            fill_tape=None
            if p["kind"]=="limit":
                # A print before the simulated order arrives cannot execute it.
                boundary=max(p.get("after",p["t"]),p["t"]+r.latency_ms-1)
                if p["side"]>0:
                    fill_tape=db.val("SELECT SUM(qty) FROM tape WHERE t>? AND t<=? AND price<? AND buyer_maker=1",(boundary,t,p["limit"])) or 0
                else:
                    fill_tape=db.val("SELECT SUM(qty) FROM tape WHERE t>? AND t<=? AND price>? AND buyer_maker=0",(boundary,t,p["limit"])) or 0
                p["after"]=t
            low=(p["limit"]-r.tick if fill_tape else b["ask"])
            high=(p["limit"]+r.tick if fill_tape else b["bid"])
            f=fill(a,p,t,b["bid"],b["ask"],size,r,low=low,high=high,maker_volume=fill_tape)
            if f:
                db.sql("INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?)",(ident,f["t"],f["signal_t"],f["side"],f["price"],f["qty"],f["fee"],f["pnl"],f["reason"]))
                done=p["qty"]*mid<r.min_notional or p["qty"]<r.min_qty
                db.sql("UPDATE signals SET status=? WHERE version=? AND t=?",("filled" if done else "partial",ident,p["t"]))
                if done: a.pending=None
        forced=reason!="strategy allocation" and a.qty*mid>=r.min_notional
        if a.pending is None and (a.last_signal!=latest or forced):
            a.pending=plan(a,goal,mid,t,s,reason,r)
            a.last_signal=latest
            if a.pending and reason=="strategy allocation":
                a.pending["reason"]=f"{s.family} / {s.gate} / target {goal:.2%}"
            db.sql("INSERT INTO signals VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",(ident,t,goal,
                    a.pending["reason"] if a.pending else f"{s.family}: {reason}","pending" if a.pending else "hold"))

def review(db,t,r):
    diagnostic_report(db,t)
    rows=db.rows("SELECT id,role,opened FROM accounts WHERE role IN ('champion','challenger','winding_down') AND id NOT LIKE ? ORDER BY id"+(" FOR UPDATE" if db.pg else ""),("diagnostic/%",))
    qualified=[]
    print("PAPER_REVIEW", t, "accounts", len(rows), "min_days", r.paper_min_days,
          "min_closes", r.paper_min_closes, "dd_limit", r.degrade_drawdown, flush=True)
    for row in rows:
        m,_=portfolio_metrics(db,row["id"],max(row["opened"],t-30*DAY),t+1)
        if not m: continue
        if row["role"]=="winding_down": continue
        print("PAPER_EVIDENCE", enc({
            "version": row["id"], "opened": row["opened"], "as_of": t,
            "observed_minutes": m["observed_minutes"], "closes": m["closes"],
            "net": m["net_return"], "drawdown": m["drawdown"], "sharpe": m["sharpe"],
        }), flush=True)
        weak=m["drawdown"]>=r.degrade_drawdown or (m["closes"]>=r.paper_min_closes and m["net_return"]<0 and (m["sharpe"] or 0)<-.5)
        if weak:
            # Keep marking and unwind on the next fresh book.
            a=Account(**json.loads(db.val("SELECT state FROM accounts WHERE id=?",(row["id"],))))
            a.halted=True
            db.sql("UPDATE accounts SET role='winding_down',state=? WHERE id=?",(enc(a.__dict__),row["id"]))
            db.event("disqualification",row["id"],t);continue
        if t-row["opened"]>=r.paper_min_days*DAY and m["observed_minutes"]>=.90*min(r.paper_min_days,30)*1440 and m["closes"]>=r.paper_min_closes and m["net_return"]>0 and (m["sharpe"] or 0)>0:
            control=db.val("SELECT result FROM experiments WHERE version=? AND stage='holdout' AND ts<=? ORDER BY ts DESC LIMIT 1",(row["id"],row["opened"]))
            if control and json.loads(control).get("passed") is True:
                qualified.append(((m["sharpe"] or 0)-3*m["drawdown"],row["id"]))
    if qualified:
        champion=max(qualified)[1]
        old=db.val("SELECT id FROM accounts WHERE role='champion'")
        if old!=champion:
            db.sql("UPDATE accounts SET role='challenger' WHERE role='champion'")
            db.sql("UPDATE accounts SET role='champion' WHERE id=?",(champion,))
            db.event("champion",champion,t)
