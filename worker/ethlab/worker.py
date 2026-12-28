import argparse
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import random
import signal
import threading
import time
import traceback
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import requests
from websockets.sync.client import connect
from .arena import Arena,quote,review,start_diagnostics,stream_boundary
from .config import DAY,MINUTE,FRAMES,Rules,runtime_url
from .db import Store,enc,now_ms
from .market import ArchiveLimit,STREAM,INSERT_BAR,candle,download,exchange_rules,ms,public,rest_tail,save_archive,seed_archives
from .research import HOUR,evaluate,open_holdouts,setup
from .views import reports,snapshot
from .gaps import reconcile
from .bookstudy import consider

log=logging.getLogger("ethlab")
STOP=threading.Event()
BOOT=now_ms()

def rules(db):
    return Rules.load({**db.get("rules",{}),**db.get("filters",{})})

def record_error(db,kind,exc):
    # Never serialize request objects, DSNs, Telegram URLs, headers or environment.
    text=f"{kind} / {type(exc).__name__}"
    log.warning("%s",text)
    try: db.event("error",text)
    except Exception: pass

def sync_rest(db,t):
    last=db.get("rest")
    refresh=not db.get("filters_ready") or not last or t-last.get("filters_checked",0)>=6*HOUR
    try:
        clock=int(public("time")["serverTime"])
        if abs(clock-now_ms())>8000:
            raise ValueError("Clock skew")
        if refresh:
            db.set("filters",exchange_rules());db.set("filters_ready",True);checked=t
        else: checked=last["filters_checked"]
    except Exception:
        # Resume only after the exchange clock and current filters are verified.
        db.set("filters_ready",False)
        db.set("market_ready",False)
        raise
    for tf,width in FRAMES.items():
        previous=db.val("SELECT MAX(t) FROM candles WHERE tf=?",(tf,))
        interval=width*MINUTE
        if previous is None or clock-previous>145*interval:
            rest_tail(db,tf,224,at=clock)
        elif clock-previous>=2*interval:
            rest_tail(db,tf,224,start=previous+interval,at=clock)
    # Backfill the recent outage in chronological pages. Older candles come from audited archives.
    frontier=db.get("recent_frontier",clock-2*DAY)
    for _ in range(2):
        if frontier>=clock-MINUTE: break
        rows=rest_tail(db,"1m",1000,start=frontier,at=clock)
        if not rows: break
        end=rows[-1][0]+MINUTE
        if end<=frontier: break
        if rows[0][0]>frontier+MINUTE: db.event("data_quality","Missing minutes in REST repair range")
        db.set("recent_frontier",end);frontier=end
    db.set("rest",dict(t=now_ms(),filters_checked=checked,server_time=clock))

def archive_capacity(db, r):
    # Imported manifests can have nonzero original sizes and no resident bytes.
    used = int(db.val("SELECT SUM(length(data)) FROM archives") or 0)
    free = max(0, r.archive_budget_mb*1024**2 - used)
    return dict(stored_bytes=used, free_bytes=free, tape_bytes=max(0, free-64*1024**2))


def tape_headroom(db, capacity):
    # A marginal balance used to trigger thousands of futile large ZIP requests.
    # Keep all jobs queued. Resume when the allowance fits an observed daily file.
    smallest = db.val("SELECT min(size) FROM archives WHERE kind='aggTrades'")
    return capacity["tape_bytes"] >= max(1000000, smallest or 0)


def archive_status(db, r, t):
    capacity=archive_capacity(db,r)
    pending=db.rows("SELECT CASE WHEN substr(id,1,5)='tape/' THEN 'tape' ELSE 'bars' END AS category,"
                    "count(*) AS n FROM jobs WHERE kind='archive' AND state='ready' GROUP BY 1")
    return dict(**capacity,tape_allowed=tape_headroom(db,capacity),
                pending={row["category"]:row["n"] for row in pending},
                attempts_this_hour=db.get("archive_quota",{}).get(str(t//HOUR),0),
                hourly_limit=r.archive_jobs_per_hour)


def archive_job(db, job, r):
    kind,period=json.loads(job["args"])
    if db.val("SELECT sha FROM archives WHERE kind=? AND period=?",(kind,period)): return
    capacity=archive_capacity(db,r)
    remaining=capacity["tape_bytes" if kind=="aggTrades" else "free_bytes"]
    if remaining<1000000: raise ArchiveLimit("Archive storage budget reached")
    data,sha=download(kind,period,min(remaining,50*1024**2))
    save_archive(db,kind,period,data,sha)


def archive_tick(db, t, r):
    hour = str(t//HOUR)
    used = db.get("archive_quota",{}).get(hour,0)
    if used >= r.archive_jobs_per_hour:
        return
    capacity = archive_capacity(db, r)
    if capacity["free_bytes"] < 1000000:
        return
    job = db.claim(t, allow_tape=tape_headroom(db,capacity))
    if not job:
        return
    db.set("archive_quota",{hour:used+1})
    try:
        archive_job(db,job,r)
    except Exception as exc:
        code = type(exc).__name__
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            code = "HTTP_" + str(exc.response.status_code)
        limit = isinstance(exc, ArchiveLimit)
        delay = DAY if limit else min(DAY, (2**min(10,job["tries"]))*MINUTE)
        db.sql("UPDATE jobs SET due=?,lease=0,error=? WHERE id=?",(t+delay,code,job["id"]))
        db.event("archive_budget" if limit else "archive_retry",job["id"]+" / "+code)
    else:
        db.sql("UPDATE jobs SET state='done',lease=0,error=NULL WHERE id=?",(job["id"],))
        code = "done"
    print("ARCHIVE_JOB",job["id"],code,flush=True)


def import_seed(db,path):
    manifest=json.loads((Path(path)/"manifest.json").read_text())
    if manifest["symbol"]!="ETHUSDT" or manifest["market"]!="Binance Spot": raise ValueError("Wrong seed market")
    counts={}
    for i in manifest["archives"]:
        if "rows" not in i: continue
        counts[i["tf"]]=counts.get(i["tf"],0)+i["rows"]
        if i["tf"]!="1m" or db.val("SELECT sha FROM archives WHERE kind='1m' AND period=?",(i["period"],)): continue
        file=Path(path)/"1m"/f"ETHUSDT-1m-{i['period']}.zip"
        save_archive(db,"1m",i["period"],file.read_bytes(),i["sha256"])
    db.set("seed",{"through_exclusive":manifest["through_exclusive"],"rows":counts})
    return counts

def batch_tape(db,buffer):
    if not buffer: return
    buf=sorted(buffer,key=lambda x:x[0])
    with db.tx():
        previous=db.get("trade_id")
        if previous is not None:
            latest=previous
            for row in buf:
                if row[0]>latest+1:
                    db.set("tape_gap",{"from":latest+1,"to":row[0]-1,"observed":now_ms()})
                    db.event("data_quality",f"Trade gap {latest+1}..{row[0]-1}")
                latest=max(latest,row[0])
        db.many("INSERT INTO tape VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",buf)
        db.set("trade_id",max(previous or -1,buf[-1][0]))
    buffer.clear()

def live(db):
    backoff=1
    while not STOP.is_set():
        buffer=[]
        try:
            with connect(STREAM,open_timeout=10,close_timeout=3,ping_interval=20,ping_timeout=15,max_queue=256) as ws:
                arena=Arena()
                stream_boundary(db,"connected",now_ms())
                recent=public("trades",symbol="ETHUSDT",limit=1000)
                buffer.extend((int(v["id"]),ms(v["time"]),float(v["price"]),float(v["qty"]),int(v["isBuyerMaker"])) for v in recent)
                batch_tape(db,buffer)
                last_trade=0;last_book=0;flush=now_ms()
                depth_seen=flush
                depth_id=(db.get("last_book") or {}).get("u",-1)
                while not STOP.is_set():
                    msg=json.loads(ws.recv(timeout=20)); t=now_ms(); v=msg["data"]
                    # Trades alone can keep recv() alive indefinitely if depth freezes.
                    if t-depth_seen>30000:
                        raise TimeoutError("Order book stopped advancing")
                    if msg["stream"].endswith("@trade"):
                        trade_t=ms(v["T"])
                        if float(v["p"])<=0 or float(v["q"])<=0: continue
                        buffer.append((int(v["t"]),trade_t,float(v["p"]),float(v["q"]),int(v["m"])))
                        last_trade=max(last_trade,trade_t)
                    elif "@depth5" in msg["stream"] and t-last_book>=2000:
                        batch_tape(db,buffer);r=rules(db)
                        book=quote(t,v)
                        arena.on_book(db,book,r,now_ms(),0<=t-last_trade<=r.max_age_s*1000)
                        if book["u"]>depth_id:
                            depth_id=book["u"];depth_seen=t;backoff=1
                        last_book=t
                    elif "@kline" in msg["stream"] and v["k"]["x"]:
                        k=v["k"];row=candle([k["t"],k["o"],k["h"],k["l"],k["c"],k["v"],k["T"],k["q"],k["n"]])
                        db.sql(INSERT_BAR,("1m",*row))
                    if t-flush>=2500 or len(buffer)>500:
                        batch_tape(db,buffer);flush=t
        except Exception as e:
            try: batch_tape(db,buffer)
            except Exception: pass
            stream_boundary(db,"reconnecting",now_ms())
            log.warning("Spot stream reconnect: %s",type(e).__name__)
            db.event("disconnect",type(e).__name__);STOP.wait(backoff+random.random())
            backoff=min(60,backoff*2)

def expire_observations(db, t, r):
    if t - db.get("dense_retention_at", 0) < 5 * MINUTE:
        return
    with db.tx():
        db.sql("DELETE FROM tape WHERE t<?", (t - r.tape_retention_minutes * MINUTE,))
        db.sql("DELETE FROM books WHERE t<?", (t - r.book_retention_minutes * MINUTE,))
        db.set("dense_retention_at", t)

def housekeeping(db,t):
    day=t//DAY
    if db.get("maintenance_day")==day: return
    with db.tx():
        seed_archives(db,t)
        reports(db,t)
        db.sql("DELETE FROM candles WHERE tf='1m' AND t<?",(min(t-7*DAY,db.get("archive_tail",0)),))
        db.set("maintenance_day",day)
    notify_reports(db)

def notify_reports(db):
    token=os.getenv("TELEGRAM_BOT_TOKEN");chat=os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat: return
    for row in db.rows("SELECT * FROM reports WHERE delivery='saved' ORDER BY t LIMIT 2"):
        body=json.loads(row["body"])
        working=body.get("working_fills","unknown")
        refs=body.get("reference_fills","unknown")
        diagnostic=body.get("diagnostic_fills","unknown")
        text=(f"ETH Quant Lab · {row['kind']}\n{body['tested']} tested · {body['qualified']} passed validation"
              f"\nVirtual fills · strategies {working} · references {refs} · diagnostics {diagnostic}")
        for item in body["ranking"][:3]: text+=f"\n{item['id']} {item['net_return']:+.2%} · DD {item['drawdown']:.2%}"
        # Claim before delivery. A timeout remains ambiguous and is never auto-sent twice.
        if db.sql("UPDATE reports SET delivery='sending' WHERE id=? AND delivery='saved'",(row["id"],)).rowcount!=1:continue
        try:
            res=requests.post("https://api.telegram.org/bot"+token+"/sendMessage",json={"chat_id":chat,"text":text},timeout=10)
            status="sent" if res.ok else "failed"
        except requests.RequestException: status="unknown"
        db.sql("UPDATE reports SET delivery=? WHERE id=?",(status,row["id"]))

def background(db):
    last_research=0; last_rest=0; next_perp=0; next_archive=0
    while not STOP.is_set():
        t=now_ms();r=rules(db)
        try:
            expire_observations(db,t,r)
            if t-last_rest>=60000:
                last_rest=t
                try: sync_rest(db,t)
                except Exception as exc: record_error(db,"rest_sync",exc)
            housekeeping(db,t)
            if t-last_research>=15*MINUTE:
                reconcile(db,t)
                # Charge a reservation before starting, so recurrent failures cannot steal a new budget on every restart.
                day=str(t//DAY);ledger=db.get("cpu_reservations",{})
                used=ledger.get(day,0)
                if used+r.research_cpu_seconds<=4*r.research_cpu_seconds:
                    before=time.process_time()
                    db.set("cpu_reservations",{day:used+r.research_cpu_seconds})
                    try: evaluate(db,t,r,bulk=True);open_holdouts(db,t,r);consider(db,t,r)
                    finally:
                        actual=math.ceil(time.process_time()-before)
                        db.set("cpu_reservations",{day:used+actual})
                with db.tx(): review(db,t,r)
                notify_reports(db); last_research=t
            if t >= next_perp:
                from .perpetual import cycle, safe_sample_time, SAMPLE_INTERVAL
                try:
                    at = now_ms()
                    next_perp = safe_sample_time(at)
                    if next_perp == at:
                        next_perp = cycle(db, at)
                except Exception as e:
                    next_perp = now_ms() + SAMPLE_INTERVAL
                    record_error(db,"perp_research",e)
            if t >= next_archive:
                next_archive = min(t+MINUTE,(t//HOUR+1)*HOUR)
                archive_tick(db,t,r)
        except Exception as e: record_error(db,"maintenance",e)
        STOP.wait(4)

def serve_http(url):
    class API(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def reply(self,status,value):
            data=enc(value).encode();self.send_response(status);self.send_header("Content-Type","application/json")
            self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
        def authorized(self,key):
            val=os.getenv(key,"")
            return len(val)>=24 and hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+val)
        def do_GET(self):
            if self.path not in ("/health","/v1/state"): return self.reply(404,{})
            if self.path=="/v1/state" and not self.authorized("LAB_READ_TOKEN"):return self.reply(401,{})
            try:
                with contextlib.closing(Store(url,False)) as db:
                    if self.path=="/health":
                        h=db.get("heartbeat",{})
                        return self.reply(200 if now_ms()-h.get("t",0)<90000 else 503,{"heartbeat":h.get("t")})
                    data=db.get("snapshot")
                    return self.reply(200 if data else 503,data or {"status":"starting"})
            except Exception:return self.reply(503,{"status":"database unavailable"})
        def do_POST(self):
            if self.path!="/v1/control": return self.reply(404,{})
            if not self.authorized("LAB_ADMIN_TOKEN"):return self.reply(401,{})
            try:
                n=int(self.headers.get("Content-Length",0))
                if not 1<=n<=8192: return self.reply(400,{})
                data=json.loads(self.rfile.read(n))
                with contextlib.closing(Store(url,False)) as db,db.tx():
                    if set(data)=={"kill"} and type(data["kill"])==bool: db.set("kill",data["kill"])
                    elif set(data)=={"rules"} and isinstance(data["rules"],dict):
                        changes={**db.get("rules",{}),**data["rules"]};Rules.load(changes);db.set("rules",changes)
                    else:return self.reply(400,{"error":"Invalid control"})
                    db.event("control","Owner updated "+next(iter(data)))
                return self.reply(200,{"saved":True})
            except (ValueError,TypeError): return self.reply(400,{"error":"Invalid values"})
            except Exception:return self.reply(503,{})
    srv=ThreadingHTTPServer(("0.0.0.0",int(os.getenv("PORT","8080"))),API)
    srv.timeout=1
    while not STOP.is_set():srv.handle_request()
    srv.server_close()

def service(fn,url):
    while not STOP.is_set():
        try:
            with contextlib.closing(Store(url,False)) as db: fn(db)
        except Exception as exc:
            log.warning("Restarting %s after %s",fn.__name__,type(exc).__name__)
            STOP.wait(4)

def forward_sandbox(db):
    # Dedicated connection and failure boundary. The market reader never waits on this loop.
    from .forward import poll
    while not STOP.is_set():
        cfg=rules(db)
        # A short reconnect can happen entirely between sandbox polls.
        epoch=max(BOOT,db.get("stream",{}).get("t",0))
        result=poll(db,cfg,epoch)
        if result:
            try:
                from .coverage import poll as survey
                survey(db,result["book"],cfg,epoch)
            except Exception as exc:
                log.warning("Survey skipped: %s",type(exc).__name__)
            try:
                from .shorts import poll as synthetic_short
                synthetic_short(db,result["book"],cfg,epoch)
            except Exception as exc:
                log.warning("Short survey skipped: %s",type(exc).__name__)
        STOP.wait(4)

def checkpoint_ready(snap, now, boot, started):
    if (snap.get("heartbeat") or {}).get("boot") != boot or now-snap.get("asof",0)>90000:
        return False
    if now-started >= 65000:
        # Even a stalled stream needs to be visible to the owner.
        return True
    return (snap.get("market_ready") is True
            and (snap.get("stream") or {}).get("t",0) >= started
            and (snap.get("book") or {}).get("t",0) >= started
            and (snap.get("shorts") or {}).get("asof",0) >= started)


def checkpoint_summary(snap):
    c=snap["counts"]
    return dict(asof=snap["asof"],heartbeat=snap["heartbeat"]["t"],
                book=(snap.get("book") or {}).get("t"),spot=snap["spot_status"],
                usdm_feed=snap["perp_observation"]["state"],usdm_pair=snap["usdm_pair"]["status"],
                tested_today=snap["audit"]["tested"],passed_today=snap["audit"]["passed"],
                active=c["active"],working_fills=c["working_fills"],
                reference_fills=c["reference_fills"],diagnostic_fills=c["diagnostic_fills"],
                unknown_fills=c["unknown_fills"])


def publish_checkpoint(db):
    token = os.environ["LAB_SNAPSHOT_TOKEN"]
    leadership = db.get("leader_since", BOOT)
    while not STOP.is_set():
        snap = db.get("snapshot", {})
        if not checkpoint_ready(snap,now_ms(),BOOT,leadership):
            STOP.wait(5)
            continue
        try:
            response = requests.post("https://eth-quant-lab.vercel.app/api/worker-checkpoint",
                json={**snap, "run_mode":"railway"}, headers={"Authorization":"Bearer "+token},
                timeout=(6,50), allow_redirects=False)
            response.raise_for_status()
            if response.status_code!=204: raise ValueError("Unexpected acknowledgment")
            print("CHECKPOINT_SAVED",enc(checkpoint_summary(snap)),flush=True)
            STOP.wait(1800)
        except (requests.RequestException, ValueError) as err:
            log.warning("Dashboard delivery failed: %s", type(err).__name__)
            STOP.wait(300)

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    p=argparse.ArgumentParser();p.add_argument("mode",nargs="?",choices=("run","import","research","snapshot"),default="run");p.add_argument("--path")
    args=p.parse_args();url=runtime_url()
    with contextlib.closing(Store(url)) as db:
        if args.mode=="import":print(enc(import_seed(db,args.path)));return
        if args.mode=="snapshot":print(enc(snapshot(db)));return
        if args.mode=="research":
            setup(db,now_ms());evaluate(db,now_ms(),rules(db));open_holdouts(db,now_ms(),rules(db));return
        api = threading.Thread(target=serve_http,args=(url,),daemon=True,name="api")
        if db.pg and not db.val("SELECT pg_try_advisory_lock(718731045)"):
            if os.getenv("LAB_ROLLING_HANDOVER")!="1": raise SystemExit("Worker already running")
            api.start()
            deadline=time.monotonic()+120
            while not db.val("SELECT pg_try_advisory_lock(718731045)"):
                if time.monotonic()>=deadline: raise SystemExit("Leadership handover timed out")
                time.sleep(1)
        setup(db,now_ms());db.set("filters_ready",False);db.set("market_ready",False)
        print("EXTERNAL_LEDGER", enc(db.get("external_reservations", {})), flush=True)
        start_diagnostics(db,now_ms())
        db.set("leader_since",now_ms())
        db.event("startup","Worker acquired leadership")
        capacity=archive_capacity(db,rules(db))
        print("ARCHIVE_CAPACITY",enc(dict(**capacity,tape_allowed=tape_headroom(db,capacity))),flush=True)
        for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:STOP.set())
        threads=[threading.Thread(target=service,args=(fn,url),daemon=True,name=fn.__name__) for fn in (live,background,forward_sandbox)]
        if os.getenv("LAB_SNAPSHOT_TOKEN"):
            threads.append(threading.Thread(target=service,args=(publish_checkpoint,url),daemon=True,name="dashboard"))
        for th in threads:th.start()
        if not api.is_alive():api.start()
        threads.append(api)
        last_publish=0;last_audit=None
        try:
            while not STOP.is_set():
                t=now_ms()
                if not all(th.is_alive() for th in threads):raise RuntimeError("Worker thread exited")
                db.set("heartbeat",dict(t=t,boot=BOOT,mode="paper"))
                if t-last_publish>=30000:
                    view=snapshot(db)
                    view["archive_status"]=archive_status(db,rules(db),view["asof"])
                    db.set("snapshot",view)
                    if not last_publish or view["audit"] != last_audit:
                        print("VALIDATION_AUDIT",enc(view["audit"]),flush=True)
                        last_audit=view["audit"]
                    last_publish=t
                STOP.wait(5)
        finally:
            STOP.set()
            for th in threads:th.join(timeout=4)

if __name__=="__main__": main()
