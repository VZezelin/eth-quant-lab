import json
from datetime import datetime,timezone
from .config import DAY,MINUTE,FRAMES,Rules
from .db import enc,now_ms
from .arena import portfolio_metrics
from .research import SELECTION, SLOW_STUDIES, bulk_available
from .perpetual import FEED as PERP_FEED, SAMPLE_INTERVAL
from .usdm_forward import KEY as PAIR_KEY, STUDY as PAIR_STUDY


def fill_counts(db, start=0, end=2**62):
    rows = db.rows("SELECT f.version,a.role,count(*) AS n FROM fills f LEFT JOIN accounts a "
                   "ON a.id=f.version WHERE f.t>=? AND f.t<? GROUP BY f.version,a.role", (start,end))
    totals = dict(working_fills=0, reference_fills=0, diagnostic_fills=0, unknown_fills=0)
    for row in rows:
        role = row["role"]
        if row["version"].startswith("diagnostic/") or role in ("diagnostic","diagnostic_done"):
            key = "diagnostic_fills"
        elif role == "reference":
            key = "reference_fills"
        elif role in ("champion","challenger","winding_down","retired"):
            key = "working_fills"
        else:
            key = "unknown_fills"
        totals[key] += row["n"]
    # Preserve the original non-diagnostic total for existing consumers.
    return dict(**totals, fills=sum(totals.values())-totals["diagnostic_fills"])


def validation_audit(db, t, rows, limit):
    """Report recorded outcomes only. Never score, reclassify or query a control window."""
    day = t//DAY
    reserved = sum(item["slots"] for item in db.get("external_reservations",{}).values()
                   if item["day"]==day)
    reasons = {}
    history = dict(tested=len(rows), lower_observed=0, lower_positive=0,
                   adjusted_observed=0, adjusted_significant=0, passed=0)
    today = 0
    compared = 0
    for row in rows:
        v = row["result"]
        history["passed"] += int(v.get("passed") is True)
        lower = (v.get("monte_carlo") or {}).get("lower_return")
        if lower is not None:
            history["lower_observed"] += 1
            history["lower_positive"] += int(lower>0)
        if v.get("adjusted_p") is not None:
            history["adjusted_observed"] += 1
            history["adjusted_significant"] += int(v["adjusted_p"]<.05)
        if row["ts"]//DAY != day:
            continue
        today += 1
        required = ("stress_return","adjusted_p")
        if (not v.get("folds") or not v.get("monte_carlo") or
                not (v.get("rules") or {}).get("max_drawdown") or not v.get("neighbor_returns")
                or any(v.get(k) is None for k in required)):
            continue
        mc = v["monte_carlo"]
        dd = v["rules"]["max_drawdown"]
        compared += 1
        checks = {
            "positive_folds": sum(f["net_return"]>0 for f in v["folds"])>=2,
            "closed_trades": sum(f["closes"] for f in v["folds"])>=12,
            "drawdown": max(f["drawdown"] for f in v["folds"])<dd,
            "cost_stress": v["stress_return"]>0,
            "neighbor_returns": min(v["neighbor_returns"])>0,
            "lower_return": (mc.get("lower_return") or 0)>0,
            "drawdown_95": mc.get("drawdown95") is not None and mc["drawdown95"]<dd,
            "adjusted_p": v["adjusted_p"]<.05,
        }
        if v.get("search_protocol") == SELECTION:
            checks["paper_activity"] = max(f["max_closes_30d"] for f in v["folds"]) >= v["rules"]["paper_min_closes"]
        if "walk_forward_positive" in v:
            checks["walk_forward"] = v["walk_forward_positive"]>=2
        if "distinct_neighbors" in v:
            checks["distinct_neighbors"] = v["distinct_neighbors"]
        for name, passed in checks.items():
            if not passed:
                reasons[name] = reasons.get(name,0)+1
    return dict(day=day*DAY, limit=limit, tested=today, reserved=reserved, compared=compared,
                remaining=max(0,limit-today-reserved), released=bulk_available(t,limit,today,reserved),
                passed=sum(row["ts"]//DAY==day and row["result"].get("passed") is True for row in rows),
                failed_checks=reasons,history=history)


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

def spot_status(db,t,book,stream,kill,max_age_s):
    """State at observation time. A healthy process alone does not establish market freshness."""
    if kill: return "paused"
    if not stream or stream.get("state")!="connected": return "disconnected"
    if not book or book["t"]<stream.get("t",0): return "waiting_for_book"
    if not 0 <= t-book["t"] <= max_age_s*1000: return "stale_book"
    if not db.get("filters_ready",False): return "waiting_for_filters"
    return "ready" if db.get("market_ready",False) else "waiting_for_market"


def contract_view(db, feed, paused):
    state = db.get(PAIR_KEY)
    if not state:
        reserved = PAIR_STUDY in db.get("external_reservations", {})
        return {"status": "awaiting first sample" if reserved else "awaiting reservation"}
    if state["status"] == "funding incomplete":
        state.pop("accounts")
    elif feed.get("state") != "observed" or state["last_t"] != feed.get("last", {}).get("t"):
        state["status"] = "awaiting verified sample"
        state.pop("accounts")
    elif paused:
        state["status"] = "paused"
    return state


def snapshot(db,t=None):
    loaded=db.rows("SELECT kind,count(*) AS files,sum(n) AS rows,sum(size) AS bytes,sum(length(data)) AS resident_bytes,sum(gaps) AS gaps,min(period) AS first,max(period) AS last FROM archives GROUP BY kind")
    ex=db.rows("SELECT id,version,stage,ts,from_t,to_t,result FROM experiments ORDER BY ts DESC,id LIMIT 100")
    for e in ex: e["result"]=json.loads(e["result"])
    accounts=[]
    for row in db.rows("SELECT a.id,a.role,a.opened,a.state,v.spec FROM accounts a JOIN versions v ON a.id=v.id ORDER BY a.opened,a.id"):
        m,curve=portfolio_metrics(db,row["id"])
        state=json.loads(row.pop("state"))
        accounts.append({**row,"spec":json.loads(row["spec"]),"cash":state["cash"],"eth":state["qty"],"halted":state["halted"],"metrics":m,"curve":curve})
    vals=db.rows("SELECT ts,result FROM experiments WHERE stage='validation'")
    for v in vals:
        v["result"]=json.loads(v["result"])
    cfg={**Rules().json(),**db.get("rules",{}),**db.get("filters",{})}
    perp = db.get(PERP_FEED + "/status", {"state": "waiting"})
    latest = db.get(PERP_FEED + "/latest")
    retry_at = perp.get("retry_at", 0) if perp.get("code") == 451 else 0
    stream=db.get("stream")
    book=db.get("last_book")
    kill=db.get("kill",False)
    t=now_ms() if t is None else t
    if latest:
        perp["last"] = latest
        if perp["state"] == "observed" and t - latest["t"] > 2 * SAMPLE_INTERVAL:
            perp["state"] = "stale"
    status=spot_status(db,t,book,stream,kill,cfg["max_age_s"])
    return {"audit":validation_audit(db,t,vals,cfg["trials_per_day"]),
            "perp_observation":perp,
            "usdm_pair":contract_view(db,perp,kill),
            "perp_451_retry_at":retry_at if retry_at>t else None,
            "schema":1,"asof":t,"symbol":"ETH/USDT","mode":"paper","heartbeat":db.get("heartbeat"),"forward":db.get("forward/v1/view"),"survey":db.get("survey/v1/view"),
            "shorts":db.get("synthetic_short/v1/view"),"short_survey":db.get("synthetic_short/v1/survey"),
            "book":book,"market_ready":status=="ready","spot_status":status,
            "bars":db.rows("SELECT t,o,h,l,c,v FROM (SELECT * FROM candles WHERE tf='1h' ORDER BY t DESC LIMIT 168) AS bars ORDER BY t"),
            "frames":{tf:db.rows("SELECT t,c FROM (SELECT t,c FROM candles WHERE tf=? ORDER BY t DESC LIMIT 168) AS series ORDER BY t",(tf,)) for tf in FRAMES},
            "seed":db.get("seed"),"depth":json.loads(db.val("SELECT levels FROM books ORDER BY t DESC LIMIT 1") or "[]"),
            "versions":{v["id"]:{**v,"spec":json.loads(v["spec"])} for v in db.rows("SELECT id,created,method,parent,spec FROM versions ORDER BY created DESC LIMIT 180")},
            "gap_reconciliation":db.rows("SELECT status,count(*) AS ranges,sum(found) AS recovered FROM gaps GROUP BY status"),
            "accounts":accounts,"slow_validation":slow_validation(db),
            "experiments":ex,"archives":loaded,"kill":kill,"rules":cfg,
            "trades":db.rows("SELECT * FROM fills ORDER BY t DESC LIMIT 160"),
            "signals":db.rows("SELECT * FROM signals ORDER BY t DESC LIMIT 100"),
            "events":db.rows("SELECT t,kind,message FROM events ORDER BY t DESC LIMIT 100"),
            "reports":[{**v,"body":json.loads(v["body"])} for v in db.rows("SELECT * FROM reports ORDER BY t DESC LIMIT 16")],
            "counts":{"tested":len(vals),"rejected":sum(v["result"].get("passed") is False for v in vals),
                      "active":sum(v["role"] in ("champion","challenger") for v in accounts),
                      "references":sum(v["role"]=="reference" for v in accounts),
                      **fill_counts(db),
                      "tape":db.val("SELECT count(*) FROM tape")},
            "queue":db.rows("SELECT kind,state,count(*) AS n FROM jobs GROUP BY kind,state"),
            "budget":{"limit_usd":30,"actual":db.get("billing"),"last_cpu_s":db.get("last_research_cpu_s"),
                      "archive_budget_mb":cfg["archive_budget_mb"]},"design_cutoff":db.get("design_cutoff"),"stream":stream,"rest":db.get("rest"),
            "book_study":db.get("book_study"),"holdouts":db.rows("SELECT start_t,end_t,sealed,used FROM cohorts ORDER BY start_t DESC LIMIT 16")}

def reports(db,t):
    day=t//DAY*DAY
    for kind,span in [("daily",DAY),("weekly",7*DAY)]:
        if kind=="weekly" and datetime.fromtimestamp(day/1000,timezone.utc).weekday()!=0: continue
        key=f"{kind}/{day}"
        if db.val("SELECT id FROM reports WHERE id=?",(key,)): continue
        start=day-span
        ranks=[]
        for a in db.rows("SELECT id,role FROM accounts WHERE id NOT LIKE ? AND role NOT IN ('diagnostic','diagnostic_done')",("diagnostic/%",)):
            m,_=portfolio_metrics(db,a["id"],start,day,report_period=True)
            if m: ranks.append({"id":a["id"],"role":a["role"],**m})
        ranks.sort(key=lambda v:-v["net_return"])
        previous=db.val("SELECT body FROM reports WHERE kind=? ORDER BY t DESC LIMIT 1",(kind,))
        prev={v["id"]:i for i,v in enumerate(json.loads(previous)["ranking"])} if previous else {}
        for i,v in enumerate(ranks):
            v["rank_change"]=prev[v["id"]]-i if v["id"] in prev else None
        results=[json.loads(x["result"]) for x in db.rows("SELECT result FROM experiments WHERE stage='validation' AND ts>=? AND ts<?",(start,day))]
        best=sorted(results,key=lambda v:-v["score"])[:3]
        body={"start":start,"end":day,"tested":len(results),"qualified":sum(x["passed"] for x in results),"ranking":ranks,
              "drawdown_basis":"period_start_and_observed_minute_closes",
              "best_validation_scores":[x["score"] for x in best],"regimes":[x["regimes"] for x in best],
              **fill_counts(db,start,day),
              "issues":db.rows("SELECT t,kind,message FROM events WHERE t>=? AND t<? AND kind IN ('error','data_quality','disconnect','archive_retry','archive_budget') ORDER BY t DESC LIMIT 30",(start,day)),
              "billing":db.get("billing"),"first_observation":db.val("SELECT min(opened) FROM accounts")}
        db.sql("INSERT INTO reports VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",(key,t,kind,enc(body),"saved"))
