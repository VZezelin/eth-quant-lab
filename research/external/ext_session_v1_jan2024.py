"""Exploratory training-only smoke screen, January 2024. Not a qualification run.
Source: https://research.birmingham.ac.uk/en/publications/bitcoin-intraday-time-series-momentum/
ETH adaptation: long after positive first half-hour of regular NYSE session,
during its last half hour. Version ext-session-v1, one specification.
Use official Binance ETHUSDT monthly 1m ZIP and .CHECKSUM as jan0.zip and jan.sha.
https://data.binance.vision/data/spot/monthly/klines/ETHUSDT/1m/ETHUSDT-1m-2024-01.zip
Default project costs; minute-open delay approximation, session-close DD only.
This standalone screen uses default sizing and is not the production risk engine.
21 sessions, 10 simulated round trips, net -2.04806%, cash 0%, ETH gross +0.05566%.
Independent control and prospective trades have not been evaluated.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from math import floor,ceil
from zipfile import ZipFile
from hashlib import sha256
import csv, io
from pathlib import Path
p=Path('jan0.zip')
assert sha256(p.read_bytes()).hexdigest()==Path('jan.sha').read_text().split()[0]
with ZipFile(p) as z:
    rows=list(csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]))))
data={int(r[0]):tuple(map(float,r[1:6])) for r in rows}
assert len(data)==len(rows)==31*1440 and max(data)-min(data)==(len(rows)-1)*60000
cash=peak=10000
dd=fees=0
trades=[]; sessions=0; limited=0; breaches=0
tz=ZoneInfo('America/New_York')
for d in range(1,32):
    opening=datetime(2024,1,d,9,30,tzinfo=tz)
    if opening.weekday()>=5 or d in (1,15): continue
    at=lambda minute:int((opening+timedelta(minutes=minute)).timestamp()*1000)
    sessions+=1
    if data[at(29)][3]<=data[at(0)][0]: continue
    buy=ceil(data[at(361)][0]*1.00045*100)/100
    sell=floor(data[at(391)][0]*.99955*100)/100
    cap=data[at(360)][4]*.012
    limited+= cap<cash*.35/buy
    qty=floor(min(cash*.35/buy,cap)*10000)/10000
    if qty*buy<5: continue
    breaches+=qty>data[at(390)][4]*.012
    charge=qty*(buy+sell)*.001
    profit=qty*(sell-buy)-charge
    fees+=charge; cash+=profit
    peak=max(peak,cash);dd=max(dd,1-cash/peak)
    trades.append((d,round(profit,2)))
print(dict(sessions=sessions,trades=trades,net_pct=100*(cash/10000-1),closed_dd_pct=100*dd,fees=fees,entry_liquidity_caps=limited,exit_liquidity_flags=breaches,eth_month_pct=100*(data[max(data)][3]/data[min(data)][0]-1)))
