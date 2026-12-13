import json
from datetime import datetime,timezone
from .config import DAY,MINUTE,FRAMES,Rules
from .db import enc,now_ms
from .arena import portfolio_metrics
from .research import SLOW_STUDIES

def slow_validation(db):
    """Keep the three decisions visible even after they leave the latest 100 experiments."""
    decisions = {}
    for spec in SLOW_STUDIES:
        result = db.val("SELECT result FROM experiments WHERE version=? AND stage='validation' "
                        "ORDER BY ts DESC LIMIT 1", (spec.id,))
        decisions["diagnostic/"+spec.id] = (
            "queued" if result is None else "passed" if json.loads(result)["passed"] else "rejected"
        )
    return decisions

def snapshot(db,t=None):
    t=now_ms() if t is None else t
    loaded=db.rows("SELECT kind,count(*) AS files,sum(n) AS rows,sum(size) AS bytes,sum(gaps) AS gaps,min(period) AS first,max(period) AS last FROM archives GROUP BY kind")
    ex=db.rows("SELECT id,version,stage,ts,from_t,to_t,result FROM experiments ORDER BY ts DESC,id LIMIT 100")
    for e in ex: e["result"]=json.loads(e["result"])
    accounts=[]
    for row in db.rows("SELECT a.id,a.role,a.opened,a.state,v.spec FROM accounts a JOIN versions v ON a.id=v.id ORDER BY a.opened,a.id"):
        m,curve=portfolio_metrics(db,row["id"])
        state=json.loads(row.pop("state"))
        accounts.append({**row,"spec":json.loads(row["spec"]),"cash":state["cash"],"eth":state["qty"],"halted":state["halted"],"metrics":m,"curve":curve})
    vals=db.rows("SELECT result FROM experiments WHERE stage='validation'")
    cfg={**Rules().json(),**db.get("rules",{}),**db.get("filters",{})}
    return {"schema":1,"asof":t,"symbol":"ETH/USDT","mode":"paper","heartbeat":db.get("heartbeat"),"forward":db.get("forward/v1/view"),"survey":db.get("survey/v1/view"),
            "shorts":db.get("synthetic_short/v1/view"),"short_survey":db.get("synthetic_short/v1/survey"),
            "book":db.get("last_book"),"market_ready":db.get("market_ready",False),
            "bars":db.rows("SELECT t,o,h,l,c,v FROM (SELECT * FROM candles WHERE tf='1h' ORDER BY t DESC LIMIT 168) AS bars ORDER BY t"),
            "frames":{tf:db.rows("SELECT t,c FROM (SELECT t,c FROM candles WHERE tf=? ORDER BY t DESC LIMIT 168) AS series ORDER BY t",(tf,)) for tf in FRAMES},
            "seed":db.get("seed"),"depth":json.loads(db.val("SELECT levels FROM books ORDER BY t DESC LIMIT 1") or "[]"),
            "versions":{v["id"]:{**v,"spec":json.loads(v["spec"])} for v in db.rows("SELECT id,created,method,parent,spec FROM versions ORDER BY created DESC LIMIT 180")},
            "gap_reconciliation":db.rows("SELECT status,count(*) AS ranges,sum(found) AS recovered FROM gaps GROUP BY status"),
            "accounts":accounts,"slow_validation":slow_validation(db),
            "experiments":ex,"archives":loaded,"kill":db.get("kill",False),"rules":cfg,
            "trades":db.rows("SELECT * FROM fills ORDER BY t DESC LIMIT 160"),
            "signals":db.rows("SELECT * FROM signals ORDER BY t DESC LIMIT 100"),
            "events":db.rows("SELECT t,kind,message FROM events ORDER BY t DESC LIMIT 100"),
            "reports":[{**v,"body":json.loads(v["body"])} for v in db.rows("SELECT * FROM reports ORDER BY t DESC LIMIT 16")],
            "counts":{"tested":len(vals),"rejected":sum(not json.loads(v["result"])["passed"] for v in vals),
                      "active":sum(v["role"] in ("champion","challenger") for v in accounts),
                      "references":sum(v["role"]=="reference" for v in accounts),
                      "fills":db.val("SELECT count(*) FROM fills WHERE version NOT LIKE ?",("diagnostic/%",)),
                      "diagnostic_fills":db.val("SELECT count(*) FROM fills WHERE version LIKE ?",("diagnostic/%",)),
                      "tape":db.val("SELECT count(*) FROM tape")},
            "queue":db.rows("SELECT kind,state,count(*) AS n FROM jobs GROUP BY kind,state"),
            "budget":{"limit_usd":30,"actual":db.get("billing"),"last_cpu_s":db.get("last_research_cpu_s"),
                      "archive_budget_mb":cfg["archive_budget_mb"]},"design_cutoff":db.get("design_cutoff"),"stream":db.get("stream"),"rest":db.get("rest"),
            "book_study":db.get("book_study"),"holdouts":db.rows("SELECT start_t,end_t,sealed,used FROM cohorts ORDER BY start_t DESC LIMIT 16")}

def reports(db,t):
    day=t//DAY*DAY
    for kind,span in [("daily",DAY),("weekly",7*DAY)]:
        if kind=="weekly" and datetime.fromtimestamp(day/1000,timezone.utc).weekday()!=0: continue
        key=f"{kind}/{day}"
        if db.val("SELECT id FROM reports WHERE id=?",(key,)): continue
        start=day-span
        ranks=[]
        for a in db.rows("SELECT id,role FROM accounts WHERE id NOT LIKE ?",("diagnostic/%",)):
            m,_=portfolio_metrics(db,a["id"],start,day)
            if m: ranks.append({"id":a["id"],"role":a["role"],**m})
        ranks.sort(key=lambda v:-v["net_return"])
        previous=db.val("SELECT body FROM reports WHERE kind=? ORDER BY t DESC LIMIT 1",(kind,))
        prev={v["id"]:i for i,v in enumerate(json.loads(previous)["ranking"])} if previous else {}
        for i,v in enumerate(ranks):
            v["rank_change"]=prev[v["id"]]-i if v["id"] in prev else None
        results=[json.loads(x["result"]) for x in db.rows("SELECT result FROM experiments WHERE stage='validation' AND ts>=? AND ts<?",(start,day))]
        best=sorted(results,key=lambda v:-v["score"])[:3]
        body={"start":start,"end":day,"tested":len(results),"qualified":sum(x["passed"] for x in results),"ranking":ranks,
              "best_validation_scores":[x["score"] for x in best],"regimes":[x["regimes"] for x in best],
              "fills":db.val("SELECT count(*) FROM fills WHERE t>=? AND t<? AND version NOT LIKE ?",(start,day,"diagnostic/%")),
              "issues":db.rows("SELECT t,kind,message FROM events WHERE t>=? AND t<? AND kind IN ('error','data_quality','disconnect') ORDER BY t DESC LIMIT 30",(start,day)),
              "billing":db.get("billing"),"first_observation":db.val("SELECT min(opened) FROM accounts")}
        db.sql("INSERT INTO reports VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",(key,t,kind,enc(body),"saved"))
