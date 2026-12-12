import json
import math
from .config import DAY,MINUTE
from .db import enc
from .execution import Account,fill,plan,stats
from .market import df
from .research import HOUR,WARM,causal
from .strategy import Spec

def quote(t,data):
    bids,asks=data["bids"],data["asks"]
    levels=[[(float(p),float(q)) for p,q in side[:5]] for side in (bids,asks)]
    if any(not side or any(not math.isfinite(p+q) or p<=0 or q<0 for p,q in side) for side in levels):
        raise ValueError("Invalid depth")
    b,a=levels
    if b[0][0]>=a[0][0] or b!=sorted(b,reverse=True) or a!=sorted(a):
        raise ValueError("Crossed or unordered book")
    return dict(t=t,u=int(data["lastUpdateId"]),bid=b[0][0],ask=a[0][0],bq=b[0][1],aq=a[0][1],levels=levels)

def portfolio_metrics(db,ident,a=0,b=2**62):
    marks=db.rows("SELECT t,equity,eth,usdt,dd FROM marks WHERE version=? AND t>=? AND t<? ORDER BY t",(ident,a,b))
    fills=db.rows("SELECT * FROM fills WHERE version=? AND t>=? AND t<? ORDER BY t",(ident,a,b))
    if not marks: return {},[]
    initial=db.val("SELECT equity FROM marks WHERE version=? AND t<? ORDER BY t DESC LIMIT 1",(ident,a)) or 10000
    m=stats([v["t"] for v in marks],[v["equity"] for v in marks],[v["eth"]>0 for v in marks],fills,initial)
    m.pop("daily_returns",None)
    m["observed_minutes"]=len(marks)
    m["observed_days"]=len({row["t"]//DAY for row in marks})
    stride=max(1,len(marks)//140)
    selected=marks[::stride]
    if selected[-1]!=marks[-1]: selected.append(marks[-1])
    return m,[[v["t"],v["equity"]] for v in selected]

class Arena:
    def __init__(self):
        self.key=None; self.bars=None; self.targets={}; self.last=0

    def on_book(self,db,book,r,now,fresh_trade):
        t=book["t"]; mid=(book["ask"]+book["bid"])/2
        new=db.get("last_book")
        if new and book["u"]<=new["u"]: return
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
                spec=Spec(**json.loads(row["spec"])); a=Account(**json.loads(row["state"]))
                if blocked or row["role"]=="retired":
                    if a.pending:
                        db.sql("UPDATE signals SET status='cancelled' WHERE version=? AND t=?",(row["id"],a.pending["t"]))
                        a.pending=None
                else:
                    if spec.id not in self.targets:
                        self.targets[spec.id]=float(causal(self.bars,spec).iloc[-1])
                    target=self.targets[spec.id]
                    raw_reference=row["role"]=="reference" and spec.family in ("cash","hold")
                    goal,reason=(target,"strategy allocation") if raw_reference else a.risk(t,mid,vol,r,target)
                    self.process(db,row["id"],spec,a,goal,reason,latest,book,r)
                value=a.equity(mid);a.peak=max(a.peak,value)
                role="retired" if row["role"]=="winding_down" and a.qty*mid<r.min_notional else row["role"]
                db.sql("UPDATE accounts SET state=?,role=? WHERE id=?",(enc(a.__dict__),role,row["id"]))
                bar=t//MINUTE*MINUTE
                db.sql("INSERT INTO marks VALUES (?,?,?,?,?,?) ON CONFLICT(version,t) DO UPDATE SET equity=excluded.equity,eth=excluded.eth,usdt=excluded.usdt,dd=excluded.dd",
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
                boundary=p.get("after",p["t"])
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
    rows=db.rows("SELECT id,role,opened FROM accounts WHERE role IN ('champion','challenger','winding_down') ORDER BY id"+(" FOR UPDATE" if db.pg else ""))
    qualified=[]
    print("PAPER_REVIEW", t, "accounts", len(rows), "min_days", r.paper_min_days,
          "min_closes", r.paper_min_closes, "dd_limit", r.degrade_drawdown, flush=True)
    for row in rows:
        m,_=portfolio_metrics(db,row["id"],t-30*DAY,t+1)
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
            qualified.append(((m["sharpe"] or 0)-3*m["drawdown"],row["id"]))
    if qualified:
        champion=max(qualified)[1]
        old=db.val("SELECT id FROM accounts WHERE role='champion'")
        if old!=champion:
            db.sql("UPDATE accounts SET role='challenger' WHERE role='champion'")
            db.sql("UPDATE accounts SET role='champion' WHERE id=?",(champion,))
            db.event("champion",champion,t)
