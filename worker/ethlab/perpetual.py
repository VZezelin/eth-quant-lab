"""Read-only ETHUSDT perpetual research. One frozen rule, three directions."""
import hashlib
import calendar
import requests
import numpy as np
import pandas as pd
from .config import DAY, MINUTE
from .market import zipped_rows

HOUR = 60 * MINUTE
ROOT = "https://data.binance.vision/data/futures/um/monthly"
API = "https://fapi.binance.com/fapi/v1/"
KEY = "perp-reclaim-v1"
MODES = ("long", "short", "both")
COST = .00165  # Per side: 10 bps fee, 1.5 half-spread, 5 slippage.
MONTHS = [f"2025-{month:02}" for month in range(1,13)]

def archive(kind, month):
    suffix = "" if kind == "fundingRate" else "/1h"
    tag = "fundingRate" if not suffix else "1h"
    url = f"{ROOT}/{kind}/ETHUSDT{suffix}/ETHUSDT-{tag}-{month}.zip"
    def get(url):
        reply = requests.get(url, timeout=(4, 12))
        reply.raise_for_status()
        return reply
    digest = get(url+".CHECKSUM").text.split()[0].lower()
    blob = get(url).content
    if len(blob)>2000000 or hashlib.sha256(blob).hexdigest()!=digest:
        raise ValueError("Invalid futures archive")
    return list(zipped_rows(blob))

def history(month):
    bars = archive("klines",month)
    marks = archive("markPriceKlines",month)
    rates = archive("fundingRate",month)
    def stamp(x):
        return int(x) if int(x)<10**14 else int(x)//1000
    data = [[stamp(b[0]), *map(float,b[1:5])] for b in bars]
    df = pd.DataFrame(data,columns=["t","o","h","l","c"]).set_index("t")
    first = int(pd.Timestamp(month+"-01",tz="UTC").timestamp()*1000)
    hours = calendar.monthrange(int(month[:4]),int(month[5:]))[1]*24
    expected = np.arange(first,first+hours*HOUR,HOUR)
    if not np.array_equal(df.index,expected) or [stamp(b[0]) for b in marks]!=list(expected):
        raise ValueError("Incomplete futures price history")
    df["fund"] = 0.
    if not rates:
        raise ValueError("Missing funding")
    seen = set()
    for ts,interval,rate,*_ in rates:
        tick = stamp(ts)//HOUR*HOUR
        if tick in seen or tick not in df.index or stamp(ts)-tick>60000:
            raise ValueError("Unexpected funding schedule")
        seen.add(tick)
        # Hour-open mark approximates settlement mark at the funding timestamp.
        df.loc[tick,"fund"] = float(rate)*float(marks[(tick-first)//HOUR][1])
    if max(np.diff([first-HOUR]+sorted(seen)+[first+hours*HOUR]))>9*HOUR:
        raise ValueError("Funding gap")
    return df

def signals(df):
    x = df.copy()
    x.index = pd.to_datetime(x.index,unit="ms",utc=True)
    four = x.c.resample("4h").last()
    trend = four.rolling(20).mean().diff(3)
    regime = np.sign(trend.shift(1)).reindex(x.index,method="ffill")
    avg = x.c.rolling(12).mean()
    buy = (regime>0)&(x.l.shift(1)<=avg.shift(1))&(x.c>x.h.shift(1))
    sell = (regime<0)&(x.h.shift(1)>=avg.shift(1))&(x.c<x.l.shift(1))
    ls = pd.Series(np.nan,index=x.index)
    ss = ls.copy()
    ls[buy]=1
    ls[(regime<=0)|(x.c<avg)]=0
    ss[sell]=-1
    ss[(regime>=0)|(x.c>avg)]=0
    return ls.ffill().fillna(0).to_numpy(),ss.ffill().fillna(0).to_numpy()

def replay(df,start,end):
    long,short = signals(df)
    idx = np.flatnonzero((df.index>=start)&(df.index<end))
    output = {}
    for mode,sig in zip(MODES,(long,short,long+short)):
        cash=peak=10000.
        qty=draw=0.
        trades=0
        for i in idx:
            price=float(df.o.iloc[i])
            cash-=qty*float(df.fund.iloc[i])
            side=int(sig[i-1]) if i else 0
            if side!=np.sign(qty):
                trades+=int(qty!=0)
                cash-=abs(qty)*price*COST
                qty=side*max(0,cash)/(price*(1+COST))
                cash-=abs(qty)*price*COST
            next_px=float(df.o.iloc[i+1]) if i+1<len(df) and i!=idx[-1] else float(df.c.iloc[i])
            cash+=qty*(next_px-price)
            if i==idx[-1]:
                cash-=abs(qty)*next_px*COST
                trades+=int(qty!=0)
            peak=max(peak,cash)
            draw=max(draw,1-cash/peak)
        output[mode]=dict(net=round(cash/10000-1,5),dd=round(draw,5),closed=trades)
    return output

def observe(db,t):
    # Freeze a prospective shadow observation at the first live bid/ask of each hour.
    def get(endpoint,**params):
        res=requests.get(API+endpoint,params=dict(symbol="ETHUSDT",**params),timeout=(4,8))
        if not res.ok:
            print("PERP_FEED_STATUS",endpoint,res.status_code,flush=True)
        res.raise_for_status()
        return res.json()
    bars=get("klines",interval="1h",limit=200)
    rows=[[int(b[0]),*map(float,b[1:5])] for b in bars if int(b[6])<t]
    df=pd.DataFrame(rows,columns=["t","o","h","l","c"]).set_index("t")
    if len(df)<120 or df.index[-1]!=t//HOUR*HOUR-HOUR or not np.all(np.diff(df.index)==HOUR):
        raise ValueError("Stale perpetual feed")
    bidask=get("ticker/bookTicker")
    bid,ask=float(bidask["bidPrice"]),float(bidask["askPrice"])
    if not 0<bid<=ask or abs(t-int(bidask["time"]))>60000:
        raise ValueError("Stale perpetual quote")
    l,s=signals(df)
    state=db.get(KEY+"/accounts",{})
    last=state.get("t",t)
    funding=get("fundingRate",startTime=last+1,endTime=t,limit=1000) if last<t else []
    if len(funding)>=1000:
        raise ValueError("Funding catch-up requires pagination")
    mid=(bid+ask)/2
    record=dict(t=t,bid=bid,ask=ask,long=int(l[-1]),short=int(s[-1]),fills={})
    for mode,side in zip(MODES,(int(l[-1]),int(s[-1]),int(l[-1]+s[-1]))):
        acc=state.get(mode,dict(balance=10000.,qty=0.,peak=10000.,halt=False))
        qty=acc["qty"]
        balance=acc["balance"]+qty*(mid-state.get("mid",mid))
        funding_cost=sum(qty*float(z["fundingRate"])*float(z["markPrice"]) for z in funding if last<int(z["fundingTime"])<=t)
        balance-=funding_cost
        peak=max(acc["peak"],balance)
        halt=acc["halt"] or balance<=peak*.86
        if halt: side=0
        if side!=np.sign(qty):
            target=side*max(0,balance)/(mid*(1+COST))
            delta=target-qty
            fill_px=ask*1.0005 if delta>0 else bid*.9995
            fee=abs(delta)*fill_px*.001
            balance-=delta*(fill_px-mid)+fee
            record["fills"][mode]=dict(delta=delta,price=fill_px,fee=fee)
            qty=target
        state[mode]=dict(balance=balance,qty=qty,peak=peak,halt=halt,funding=funding_cost)
    state.update(t=t,mid=mid)
    with db.tx():
        db.set(KEY+"/live/"+str(t//HOUR),record)
        db.set(KEY+"/accounts",state)
    print("PERP_FORWARD",t,record["long"],record["short"],"fills",len(record["fills"]),flush=True)

def prospective_month(db,t):
    # Only months that started after registration can enter this forward record.
    anchor=db.get(KEY+"/forward_start")
    if anchor is None:
        db.set(KEY+"/forward_start",t)
        return
    now=pd.Timestamp(t,unit="ms",tz="UTC")
    month=now.normalize().replace(day=1)-pd.offsets.MonthBegin(1)
    if int(month.timestamp()*1000)<anchor:
        return
    period=month.strftime("%Y-%m")
    key=KEY+"/forward_month/"+period
    if db.get(key) is not None:
        return
    prev=history((month-pd.offsets.MonthBegin(1)).strftime("%Y-%m"))
    new=history(period)
    results=replay(pd.concat([prev,new]),new.index[0],new.index[-1]+HOUR)
    db.set(key,results)
    print("PERP_FORWARD_MONTH",period,results,flush=True)

def cycle(db,t):
    prospective_month(db,t)
    result=db.get(KEY+"/result")
    if result is None:
        # Nine development months, one untouched quarter. Fixed before loading returns.
        parts=[history(m) for m in MONTHS[:9]]
        df=pd.concat(parts)
        val=[]
        for lo,hi in [(3,6),(6,9)]:
            val.append(replay(df,parts[lo].index[0],parts[hi-1].index[-1]+HOUR))
        qualified=[k for k in MODES if all(v[k]["net"]>0 and v[k]["dd"]<.14 and v[k]["closed"]>=12 for v in val)]
        result=dict(validation=val,qualified=qualified,cash_return=0)
        if qualified:
            chosen=max(qualified,key=lambda k:min(v[k]["net"] for v in val))
            tail=pd.concat([history(m) for m in MONTHS[9:]])
            final=replay(pd.concat([df,tail]),tail.index[0],tail.index[-1]+HOUR)[chosen]
            result.update(chosen=chosen,holdout=final)
        db.set(KEY+"/result",result)
        print("PERP_RESEARCH",result,flush=True)
    retry_key = KEY + "/feed_retry_at"
    if t < db.get(retry_key, 0):
        return
    if db.get(KEY+"/live/"+str(t//HOUR)) is None or db.get(KEY+"/accounts") is None:
        try:
            observe(db,t)
        except requests.HTTPError as error:
            if error.response is None or error.response.status_code != 451:
                raise
            # Keep archive research running while the live source is unavailable.
            db.set(retry_key, t + DAY)
            print("PERP_LIVE_UNAVAILABLE", 451, "retry_at", t + DAY, flush=True)
