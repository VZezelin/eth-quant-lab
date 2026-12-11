"""ETHUSDT USD-M historical paired screen. January 2024 diagnostic; February-June development. No holdout.
Observed net percent long/short: January -2.183/-0.103; February-June -5.080/-5.060.
"""
import hashlib, urllib.request, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from itertools import product
def get(url):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=18) as r: return r.read()
        except OSError:
            if attempt==3: raise
def task(pair):
    m,k=pair
    tag='fundingRate' if k=='rates' else '1m'
    prefix={'spot':'spot/monthly/klines/ETHUSDT/1m','perp':'futures/um/monthly/klines/ETHUSDT/1m','rates':'futures/um/monthly/fundingRate/ETHUSDT'}[k]
    name=f'ETHUSDT-{tag}-2024-{m:02}.zip'
    u=f'https://data.binance.vision/data/{prefix}/{name}'
    p=Path(f'{k}-{m}.zip')
    checksum=get(u+'.CHECKSUM').decode().split()[0]
    data=p.read_bytes() if p.exists() else get(u)
    assert hashlib.sha256(data).hexdigest()==checksum
    p.write_bytes(data)
    print(p,flush=True)
def download():
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(task,product(range(1,7),['spot','perp','rates'])))
import calendar
import csv
import io
import math
from datetime import datetime
from zoneinfo import ZoneInfo
from zipfile import ZipFile
from bisect import bisect_left
from collections import defaultdict
from statistics import pstdev

MINUTE = 60_000
HOLIDAYS = {(1,1),(1,15),(2,19),(3,29),(5,27),(6,19)}

def rows(kind, month):
    with ZipFile(f'{kind}-{month}.zip') as archive:
        with archive.open(archive.namelist()[0]) as stream:
            for row in csv.reader(io.TextIOWrapper(stream)):
                if row[0].isdigit():
                    yield row

def bars(kind, month):
    table = {int(r[0]): tuple(map(float,r[1:6])) for r in rows(kind, month)}
    start = int(datetime(2024,month,1,tzinfo=ZoneInfo("UTC")).timestamp()*1000)
    n = calendar.monthrange(2024,month)[1]*1440
    assert len(table)==n and all(start+i*MINUTE in table for i in range(n))
    return table

def run(months):
    cash = {1:10000., -1:10000.}
    peaks = cash.copy()
    gross, costs, dd = (defaultdict(float) for _ in range(3))
    trades = sessions = 0
    first = None
    for m in months:
        spot, perp = bars('spot',m), bars('perp',m)
        first = first or spot[min(spot)][0]
        last = spot[max(spot)][3]
        stamps = sorted(int(r[0]) for r in rows('rates',m))
        assert stamps and max(b-a for a,b in zip(stamps,stamps[1:]))<9*3600000
        assert stamps[0]-min(spot)<9*3600000 and max(spot)-stamps[-1]<9*3600000
        for day in range(1,calendar.monthrange(2024,m)[1]+1):
            start = datetime(2024,m,day,9,30,tzinfo=ZoneInfo('America/New_York'))
            if start.weekday()>=5 or (m,day) in HOLIDAYS: continue
            sessions += 1
            t = int(start.timestamp()*1000)
            if spot[t+29*MINUTE][3]<=spot[t][0]: continue
            a,b = t+361*MINUTE,t+391*MINUTE
            # Fail if a settlement needs a mark-price fill-in.
            assert bisect_left(stamps,a)==bisect_left(stamps,b+1)
            assert pstdev(math.log(perp[a-i*MINUTE][3]/perp[a-(i+1)*MINUTE][3]) for i in range(1,61)) < .045
            trades += 1
            entry,exit = perp[a][0],perp[b][0]
            for side in (1,-1):
                size=math.floor(min(.35*cash[side]/(entry*1.00165),.012*perp[a-MINUTE][4])*1000)/1000
                assert size*exit>=5 and size<=.012*perp[b-MINUTE][4]
                move=side*size*(exit-entry)
                # 10 bps fees + 1.5 bps half-spread + 5 bps slippage each side, plus adverse tick rounding.
                tickround = math.ceil if side==1 else math.floor
                otherround = math.floor if side==1 else math.ceil
                fill1=tickround(entry*(1+side*.00065)*100)/100
                fill2=otherround(exit*(1-side*.00065)*100)/100
                drag=move-size*side*(fill2-fill1)+.001*size*(fill1+fill2)
                for i in range(a,b,MINUTE):
                    high,low=perp[i][1:3]
                    best,worst=(high,low) if side==1 else (low,high)
                    peaks[side]=max(peaks[side],cash[side]+side*size*(best-entry))
                    adverse=cash[side]+side*size*(worst-entry)-drag
                    dd[side]=max(dd[side],1-adverse/peaks[side])
                    assert adverse>=.965*cash[side] and dd[side]<.14
                cash[side]+=move-drag
                gross[side]+=move
                costs[side]+=drag
    print(months, sessions,trades,'ETH %',(last/first-1)*100, 'USDT %',0)
    for s in (1,-1):
        print(s,dict(gross_pct=gross[s]/100,cost_pct=costs[s]/100,net_pct=(cash[s]-10000)/100,dd_pct=100*dd[s]))
if __name__=="__main__":
    download()
    run([1])
    run([2,3,4,5,6])
