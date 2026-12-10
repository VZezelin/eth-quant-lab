"""Record an auditable restart of the paper worker against its PostgreSQL ledger."""
import argparse
import hashlib
import json
from pathlib import Path
from ethlab.config import runtime_url
from ethlab.db import Store,enc,now_ms
from ethlab.views import snapshot

def digest(rows):
    return hashlib.sha256(enc(rows).encode()).hexdigest()

def frozen(db,t):
    fills=db.rows("SELECT * FROM fills WHERE t<=? ORDER BY version,t,signal_t",(t,))
    ex=db.rows("SELECT * FROM experiments WHERE ts<=? ORDER BY id",(t,))
    return {"fills":len(fills),"fills_sha256":digest(fills),"evaluations":len(ex),"evaluations_sha256":digest(ex)}

p=argparse.ArgumentParser()
p.add_argument("phase",choices=("before","after"))
p.add_argument("directory",type=Path)
a=p.parse_args();d=a.directory;d.mkdir(exist_ok=True,parents=True)
db=Store(runtime_url(),False)
if a.phase=="before":
    t=now_ms()-2000
    x={"cutoff":t,"boot":db.get("heartbeat")["boot"],"book":db.get("last_book")["u"],**frozen(db,t)}
    assert x["fills"]>0 and x["evaluations"]>0
    (d/"before.json").write_text(enc(x))
else:
    x=json.loads((d/"before.json").read_text())
    checked=frozen(db,x["cutoff"])
    assert checked=={k:x[k] for k in checked}
    snap=snapshot(db);book=db.get("last_book")
    assert snap["heartbeat"]["boot"]>x["boot"] and book["u"]>x["book"] and snap["market_ready"]
    allfiles=json.loads(Path("/data/archives/manifest.json").read_text())
    files=allfiles["archives"]
    evidence={"symbol":"ETHUSDT","market":"Binance Spot","verified_utc_ms":now_ms(),"source":"Binance official public REST, WebSocket and SHA-256 ZIP archives",
        "archive_start":"2019-01-01","archive_through_exclusive":allfiles["through_exclusive"],
        "archive_files_verified":sum("sha256" in r for r in files),"archive_failures":sum("error" in r for r in files),
        "archive_rows":db.get("seed")["rows"],"archive_missing_minutes":next(v["gaps"] for v in snap["archives"] if v["kind"]=="1m"),
        "postgresql":db.val("SHOW server_version"),"restart":{"passed":True,"old_boot":x["boot"],"new_boot":snap["heartbeat"]["boot"],**checked},
        "counts_at_verification":snap["counts"],"backtest_stages":db.rows("SELECT stage,count(*) AS n FROM experiments GROUP BY stage ORDER BY stage"),
        "role_counts":db.rows("SELECT role,count(*) AS n FROM accounts GROUP BY role"),"holdouts_consumed":db.val("SELECT count(*) FROM cohorts WHERE used=1"),
        "last_quote":book,"provider_invoice_usd":None,"account_access":"Public data endpoints only","paper_seed_usdt":10000,
        "research_periods":[{"stage":e["stage"],"from":e["from_t"],"to":e["to_t"]} for e in snap["experiments"][:3]],
        "storage":{"region":"fra1","archive_drive":"market-history","postgres_drive":"research-ledger"}}
    (d/"acceptance.json").write_text(json.dumps(json.loads(enc(evidence)),indent=2))
    (d/"dashboard.json").write_text(enc(snap))
    print(enc({"evidence":True,"restart":checked,"counts":snap["counts"]}))
db.close()
