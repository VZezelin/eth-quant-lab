"""A bounded cloud run against a persistent PostgreSQL ledger."""
import argparse
import contextlib
import json
import os
import shutil
import threading
import time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from .config import DAY,Rules,runtime_url
from .db import Store,enc,now_ms
from .market import save_archive
from .research import evaluate,open_holdouts,setup
from .seed import fetch,INTERVALS
from .views import reports,snapshot
from .worker import STOP,live,sync_rest,rules,notify_reports
from .arena import review
from .gaps import reconcile
from .bookstudy import consider

def close_day(db,root,t):
    # Backfill missed daily jobs gradually. Newly closed archive days have first priority.
    today=datetime.fromtimestamp(t/1000,timezone.utc).date()
    through=db.get("seed",{}).get("through_exclusive")
    start=datetime.fromisoformat(through).date() if through else today-timedelta(days=2)
    frontier=db.get("batch_archive_next",start.isoformat())
    start=datetime.fromisoformat(frontier).date()
    for offset in range(min(2,max(0,(today-start).days))):
        day=(start+timedelta(days=offset)).isoformat()
        if shutil.disk_usage(root).free<120*1024**2:
            db.event("budget","Historical drive reserve reached");break
        ready=True
        for tf in INTERVALS:
            item=fetch((root,"daily",day,tf))
            if "error" in item:
                db.event("archive_retry",tf+"/"+day);ready=False;continue
            if tf=="1m":
                file=root/tf/f"ETHUSDT-{tf}-{day}.zip"
                save_archive(db,"1m",day,file.read_bytes(),item["sha256"])
            with (root/(day+".jsonl")).open("a") as f:
                f.write(enc(item)+"\n")
        if not ready:break
        db.set("batch_archive_next",(start+timedelta(days=offset+1)).isoformat())

def write_view(db,state_path,t):
    data=snapshot(db,t)
    data["run_mode"]="daily"
    data["batch"]=db.get("last_batch")
    dest=Path(state_path)
    tmp=dest.with_suffix(".tmp")
    tmp.write_text(enc(data));os.replace(tmp,dest)
    return data

def observed_books(db, start, finish):
    row = db.row("SELECT count(*) AS n, min(t) AS first, max(t) AS last FROM books WHERE t>=? AND t<=?",
                 (start, finish))
    return {"book_samples": row["n"], "first_book_ms": row["first"], "last_book_ms": row["last"],
            "observed_book_span_s": (row["last"] - row["first"]) / 1000 if row["n"] else None}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--state",default="/ledger/state/dashboard.json")
    parser.add_argument("--archives",type=Path,default=Path("/data/archives"))
    parser.add_argument("--observe",type=int,default=35)
    args=parser.parse_args()
    if not 10<=args.observe<=90:raise ValueError("Observation window outside budget")
    url=runtime_url()
    with contextlib.closing(Store(url)) as db:
        if db.pg and not db.val("SELECT pg_try_advisory_lock(718731045)"):
            print("Another worker owns this ledger");return
        t=now_ms();day=t//DAY
        if os.getenv("LAB_COST_OBSERVATION"):
            cost=json.loads(os.environ["LAB_COST_OBSERVATION"])
            if cost.get("source")=="Vercel Costs API" and isinstance(cost.get("usd"),(float,int)):db.set("billing",cost)
        control_path=Path(args.state).parent/"control.json"
        if control_path.exists():
            controls=json.loads(control_path.read_text())
            if db.get("control_revision")!=controls["revision"]:
                with db.tx():
                    changes={**db.get("rules",{}),**controls.get("rules",{})};Rules.load(changes);db.set("rules",changes)
                    if "kill" in controls:db.set("kill",controls["kill"])
                    db.set("control_revision",controls["revision"]);db.event("control","Applied owner control from the dashboard")
        if db.get("batch_day")==day:
            write_view(db,args.state,t)
            print("Daily run already committed");return
        setup(db,t)
        if shutil.disk_usage(Path(args.state).parent).free<96*1024**2:
            raise RuntimeError("PostgreSQL drive reserve reached")
        db.set("filters_ready",False);db.set("market_ready",False)
        sync_rest(db,t)
        close_day(db,args.archives,t)
        reconcile(db,t)
        STOP.clear()
        def observe():
            with contextlib.closing(Store(url,False)) as own:
                live(own)
        thread=threading.Thread(target=observe,daemon=True)
        stream_start=now_ms()
        observation_deadline=time.monotonic()+args.observe
        thread.start()
        try:
            r=rules(db);evaluate(db,t,r);open_holdouts(db,t,r);consider(db,t,r)
            with db.tx():review(db,t,r)
            STOP.wait(max(0.,observation_deadline-time.monotonic()))
        finally:
            STOP.set();thread.join(timeout=7)
        finished=now_ms()
        with db.tx():
            reports(db,finished);db.set("batch_day",day)
            coverage=observed_books(db,stream_start,finished)
            db.set("last_batch",{"start":t,"finish":finished,"requested_observation_s":args.observe,**coverage})
            if not coverage["book_samples"]:
                db.event("data_quality","No order book snapshots during the scheduled observation",finished)
            db.set("heartbeat",{"t":finished,"boot":t,"mode":"scheduled-complete"})
            db.set("market_ready",False);db.set("stream",{"state":"scheduled-idle","t":finished})
            db.event("batch","Daily research pass committed",finished)
        notify_reports(db)
        view=write_view(db,args.state,finished)
        print(enc({"finished":finished,"counts":view["counts"]}))

if __name__=="__main__":main()
