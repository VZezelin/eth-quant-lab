import csv
import hashlib
import io
import math
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
import pandas as pd
import requests
from .config import DAY, FRAMES, MINUTE, START

BASE = "https://data-api.binance.vision/api/v3/"
ARCHIVE = "https://data.binance.vision/data/spot/"
STREAM = "wss://data-stream.binance.vision/stream?streams=ethusdt@trade/ethusdt@depth5/ethusdt@kline_1m"
PUBLIC = frozenset(("time","klines","depth","exchangeInfo","aggTrades","trades","ticker/bookTicker"))
COLS = ["t","o","h","l","c","v","q","n"]
INSERT_BAR = "INSERT INTO candles(tf,t,o,h,l,c,v,q,n) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING"

def public(endpoint, **params):
    if endpoint not in PUBLIC:
        raise ValueError("Unknown public market endpoint")
    r=requests.get(BASE+endpoint,params=params,timeout=(5,18),allow_redirects=False)
    r.raise_for_status()
    return r.json()

def ms(t):
    x=int(t)
    return x//1000 if x>=10**15 else x

def candle(row):
    t=ms(row[0])
    o,h,l,c,v,q=map(float,[*row[1:6],row[7]])
    n=int(row[8])
    if t%MINUTE or not all(map(math.isfinite,(o,h,l,c,v,q))) or min(o,h,l,c)<=0 or l>min(o,c) or h<max(o,c) or min(v,q,n)<0:
        raise ValueError("Invalid Binance candle")
    return t,o,h,l,c,v,q,n

def df(rows):
    return pd.DataFrame(rows,columns=COLS)

def rollup(frame, tf):
    if tf not in FRAMES:
        raise ValueError("Unsupported timeframe")
    if frame.empty:
        return df([])
    x=frame.drop_duplicates("t").sort_values("t")
    width=FRAMES[tf]
    if width==1:
        return x
    g=x.groupby((x.t//(width*MINUTE))*(width*MINUTE),sort=True)
    out=g.agg(o=("o","first"),h=("h","max"),l=("l","min"),c=("c","last"),v=("v","sum"),q=("q","sum"),n=("n","sum"),count=("t","size"))
    return out.loc[out["count"]==width].drop(columns="count").rename_axis("t").reset_index()

def bounds(period):
    fmt="%Y-%m-%d" if len(period)==10 else "%Y-%m"
    start=pd.Timestamp(datetime.strptime(period,fmt),tz="UTC")
    end=start+(pd.Timedelta(days=1) if len(period)==10 else pd.offsets.MonthBegin(1))
    return int(start.timestamp()*1000),int(end.timestamp()*1000)

def archive_url(kind,period):
    bounds(period)
    cadence="daily" if len(period)==10 else "monthly"
    if kind=="1m":
        return f"{ARCHIVE}{cadence}/klines/ETHUSDT/1m/ETHUSDT-1m-{period}.zip"
    if kind=="aggTrades":
        return f"{ARCHIVE}{cadence}/aggTrades/ETHUSDT/ETHUSDT-aggTrades-{period}.zip"
    raise ValueError("Unsupported archive")

class ArchiveLimit(ValueError):
    """The compressed file cannot fit in the assigned storage allowance."""


def download(kind,period,max_bytes):
    url=archive_url(kind,period)
    checksum=requests.get(url+".CHECKSUM",timeout=(5,22))
    checksum.raise_for_status()
    want=checksum.text.split()[0].lower()
    with requests.get(url,stream=True,timeout=(5,35)) as r:
        r.raise_for_status()
        if int(r.headers.get("Content-Length",0))>max_bytes:
            raise ArchiveLimit("Archive storage budget reached")
        out=bytearray()
        for b in r.iter_content(128*1024):
            out.extend(b)
            if len(out)>max_bytes:
                raise ArchiveLimit("Archive storage budget reached")
    data=bytes(out)
    if hashlib.sha256(data).hexdigest()!=want:
        raise ValueError("Archive SHA-256 mismatch")
    return data,want

def zipped_rows(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=z.infolist()
        if len(names)!=1 or names[0].file_size>1_500_000_000:
            raise ValueError("Unexpected archive layout")
        with z.open(names[0]) as f:
            for row in csv.reader(io.TextIOWrapper(f, encoding="ascii")):
                if row and row[0].isdigit():
                    yield row

def save_archive(db,kind,period,data,sha):
    if hashlib.sha256(data).hexdigest()!=sha:
        raise ValueError("Archive digest mismatch")
    start,end=bounds(period)
    rows=0
    gaps=0
    if kind=="1m":
        raw=df([candle(x) for x in zipped_rows(data)])
        if raw.empty or not raw.t.is_monotonic_increasing or raw.t.duplicated().any() or raw.t.min()<start or raw.t.max()>=end:
            raise ValueError("Archive has invalid boundaries, duplicate or unordered candles")
        rows=len(raw)
        gaps=(end-start)//MINUTE-rows
        hourly=rollup(raw,"1h")
    elif kind=="aggTrades":
        last=-1
        for x in zipped_rows(data):
            ident=int(x[0])
            price,qty=float(x[1]),float(x[2])
            if (ident<=last or not start<=ms(x[5])<end or
                    not math.isfinite(price+qty) or min(price,qty)<=0):
                raise ValueError("Invalid aggregate trade archive")
            gaps+=int(last>=0 and ident!=last+1)
            last=ident
            rows+=1
        if not rows:
            raise ValueError("Empty trade archive")
    else:
        raise ValueError("Unsupported archive")
    with db.tx():
        old=db.val("SELECT sha FROM archives WHERE kind=? AND period=?",(kind,period))
        if old and old!=sha:
            raise ValueError("Archive revision requires explicit review")
        db.sql("INSERT INTO archives VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",(kind,period,sha,data,rows,len(data),gaps))
        if kind=="1m":
            db.many(INSERT_BAR,(("1h",*x) for x in hourly.itertuples(index=False,name=None)))
        if gaps and kind=="1m":
            from .gaps import register
            register(db,period,sha,raw.t)
        if gaps:
            db.event("data_quality",f"{period} {kind}: {gaps} missing minutes or trade sequences")
    return {"period":period,"rows":rows,"gaps":gaps,"sha256":sha}

def archive_bytes(db, kind, period):
    row = db.row("SELECT data,sha,size FROM archives WHERE kind=? AND period=?", (kind, period))
    if row["data"]:
        return bytes(row["data"])
    payload, digest = download(kind, period, int(row["size"]))
    if digest != row["sha"] or len(payload) != row["size"]:
        raise ValueError("Published archive differs from the stored manifest")
    return payload

def history(db,tf,a,b):
    if tf not in FRAMES or b<=a:
        raise ValueError("Invalid history range")
    if tf=="1h":
        bars=df(db.rows("SELECT t,o,h,l,c,v,q,n FROM candles WHERE tf='1h' AND t>=? AND t<? ORDER BY t",(a,b)))
        levels=db.rows("SELECT t,sum_imb/n AS imb FROM book_features WHERE t>=? AND t<? AND n>=30",(a,b))
        bars["imb"]=bars.t.map({x["t"]:x["imb"] for x in levels})
        return bars
    data=[]
    for item in db.rows("SELECT period FROM archives WHERE kind='1m' ORDER BY period"):
        start,end=bounds(item["period"])
        if start<b and end>a:
            blob=archive_bytes(db,"1m",item["period"])
            piece=[r for x in zipped_rows(bytes(blob)) if a<=(r:=candle(x))[0]<b]
            if piece:
                data.append(df(piece))
    tail=db.rows("SELECT t,o,h,l,c,v,q,n FROM candles WHERE tf='1m' AND t>=? AND t<? ORDER BY t",(a,b))
    if tail:
        data.append(df(tail))
    return rollup(pd.concat(data,ignore_index=True),tf) if data else df([])

def rest_tail(db,tf,limit=250,start=None,at=None):
    params={"symbol":"ETHUSDT","interval":tf,"limit":min(1000,limit)}
    if start is not None:
        params["startTime"]=int(start)
    if at is None:
        at=int(public("time")["serverTime"])
    got=[candle(r) for r in public("klines",**params) if ms(r[6])<at]
    with db.tx():
        db.many(INSERT_BAR,((tf,*x) for x in got))
    return got

def exchange_rules():
    asset=public("exchangeInfo",symbol="ETHUSDT")["symbols"][0]
    if asset["symbol"]!="ETHUSDT" or asset["status"]!="TRADING" or not asset.get("isSpotTradingAllowed",False):
        raise ValueError("Spot market unavailable")
    f={x["filterType"]:x for x in asset["filters"]}
    lot=f["LOT_SIZE"]
    market=f.get("MARKET_LOT_SIZE",{})
    return dict(tick=float(f["PRICE_FILTER"]["tickSize"]),step=max(float(lot["stepSize"]),float(market.get("stepSize",0))),
                min_qty=max(float(lot["minQty"]),float(market.get("minQty",0))),
                max_qty=min(x for x in (float(lot["maxQty"]),float(market.get("maxQty",0))) if x>0),
                min_notional=float((f.get("NOTIONAL") or f["MIN_NOTIONAL"])["minNotional"]))

def seed_archives(db,t):
    today=pd.Timestamp(t,unit="ms",tz="UTC").normalize()
    first=today.replace(day=1)
    known={(r["kind"],r["period"]) for r in db.rows("SELECT kind,period FROM archives")}
    for d in pd.date_range(pd.Timestamp(START,unit="ms",tz="UTC"),first,tz="UTC",freq="MS",inclusive="left"):
        period=d.strftime("%Y-%m")
        if ("1m",period) not in known:
            db.enqueue("bars/"+period,"archive",["1m",period],0)
    for d in pd.date_range(first,today,freq="D",inclusive="left"):
        period=d.strftime("%Y-%m-%d")
        if ("1m",period) not in known:
            db.enqueue("bars/"+period,"archive",["1m",period],1)
    # Minute archives have priority. The public aggregate tape is much larger.
    # Queue the most recent complete days first, then work backward within storage limits.
    for i,d in enumerate(reversed(pd.date_range(pd.Timestamp(START,unit="ms",tz="UTC"),today,tz="UTC",freq="D",inclusive="left"))):
        period=d.strftime("%Y-%m-%d")
        if ("aggTrades",period) not in known:
            db.enqueue("tape/"+period,"archive",["aggTrades",period],100000+i)
