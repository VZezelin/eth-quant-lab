"""Download immutable official Binance spot candle archives into a persistent directory."""
import argparse
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

INTERVALS=("1m","5m","15m","30m","1h","4h","1d")

def periods(today):
    d=date(2019,1,1)
    while (d.year,d.month)<(today.year,today.month):
        yield "monthly",d.strftime("%Y-%m")
        d=(d.replace(day=28)+timedelta(days=4)).replace(day=1)
    while d<today:
        yield "daily",d.isoformat()
        d+=timedelta(days=1)

def fetch(item):
    root,cadence,period,tf=item
    name=f"ETHUSDT-{tf}-{period}.zip"
    url=f"https://data.binance.vision/data/spot/{cadence}/klines/ETHUSDT/{tf}/{name}"
    dest=root/tf/name
    dest.parent.mkdir(exist_ok=True)
    for attempt in range(3):
        try:
            with urlopen(url+".CHECKSUM",timeout=15) as src:
                sha=src.read().decode().split()[0]
            buf=dest.read_bytes() if dest.exists() else b""
            if hashlib.sha256(buf).hexdigest()!=sha:
                with urlopen(url,timeout=35) as src:
                    buf=src.read()
                if hashlib.sha256(buf).hexdigest()!=sha:
                    raise ValueError("SHA-256 mismatch")
                tmp=dest.with_suffix(".part")
                tmp.write_bytes(buf)
                os.replace(tmp,dest)
            with ZipFile(dest) as z, z.open(z.namelist()[0]) as csv:
                rows=sum(line[:1].isdigit() for line in csv)
            return dict(tf=tf,period=period,sha256=sha,bytes=len(buf),rows=rows,url=url)
        except Exception as exc:
            error=f"{type(exc).__name__}: {exc}"
            time.sleep(2**attempt)
    return dict(tf=tf,period=period,error=error,url=url)

def main():
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument("directory",type=Path)
    arg.add_argument("--through",type=date.fromisoformat,default=datetime.now(timezone.utc).date(),help="exclusive UTC date")
    a=arg.parse_args()
    a.directory.mkdir(parents=True,exist_ok=True)
    jobs=((a.directory,k,p,tf) for k,p in periods(a.through) for tf in INTERVALS)
    with ThreadPoolExecutor(max_workers=4) as pool:
        entries=list(pool.map(fetch,jobs))
    result={"symbol":"ETHUSDT","market":"Binance Spot","through_exclusive":a.through.isoformat(),"archives":entries}
    tmp=a.directory/"manifest.tmp"
    tmp.write_text(json.dumps(result,separators=(",",":")))
    os.replace(tmp,a.directory/"manifest.json")
    print(json.dumps({tf:{"files":sum(x["tf"]==tf and "rows" in x for x in entries),
                          "rows":sum(x.get("rows",0) for x in entries if x["tf"]==tf)} for tf in INTERVALS}),flush=True)
    if any("error" in x for x in entries):
        raise SystemExit(2)

if __name__=="__main__":
    main()
