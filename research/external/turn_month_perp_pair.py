"""Development screen of the fixed UTC turn-of-month long and inverse short.

Source: https://www.inderscience.com/info/inarticle.php?artid=129336
Official Binance monthly archives, ETHUSDT USD-M. Historical costs are estimates.
"""
import calendar
import csv
import hashlib
import io
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

ROOT = 'https://data.binance.vision/data/'
MIN = 60000
URLS = {
    'perp': ('futures/um/monthly/klines/ETHUSDT/1m','1m'),
    'mark': ('futures/um/monthly/markPriceKlines/ETHUSDT/1m','1m'),
    'rates': ('futures/um/monthly/fundingRate/ETHUSDT','fundingRate'),
    'spot': ('spot/monthly/klines/ETHUSDT/1m','1m'),
}
def read_file(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url,timeout=25) as response:
                return response.read()
        except OSError:
            if attempt==2: raise

def archive(key):
    month,kind = key
    prefix,tag = URLS[kind]
    url = f'{ROOT}{prefix}/ETHUSDT-{tag}-2024-{month:02}.zip'
    path = Path(f'{kind}-{month}.zip')
    digest = read_file(url+'.CHECKSUM').decode().split()[0]
    blob = path.read_bytes() if path.exists() else read_file(url)
    assert hashlib.sha256(blob).hexdigest()==digest
    if not path.exists(): path.write_bytes(blob)

def rows(kind,month):
    with ZipFile(f'{kind}-{month}.zip') as z:
        with z.open(z.namelist()[0]) as file:
            for row in csv.reader(io.TextIOWrapper(file)):
                if row[0].isdigit(): yield row

def stamp(month,day,minute=0):
    return int(datetime(2024,month,day,0,minute,tzinfo=timezone.utc).timestamp()*1000)

def main():
    months=range(1,7)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(archive,((m,k) for m in months for k in URLS)))
    bars,marks,rates={},{},{}
    for month in months:
        rates_month=list(rows('rates',month))
        assert all(int(r[1])==8 for r in rates_month)
        by_minute={int(r[0])//MIN*MIN:float(r[2]) for r in rates_month}
        last=calendar.monthrange(2024,month)[1]
        assert set(by_minute)==set(range(stamp(month,1),stamp(month,last)+24*60*MIN,480*MIN))
        rates.update(by_minute)
        for r in rows('mark',month):
            t=int(r[0])
            if t in by_minute: marks[t]=float(r[1])
        for r in rows('perp',month):
            t=int(r[0])
            if t<stamp(month,4,2) or t>=stamp(month,last): bars[t]=tuple(map(float,r[1:6]))
    assert set(rates)==set(marks)
    benchmark_start=float(next(rows('spot',1))[1])
    benchmark_end=float(list(rows('spot',6))[-1][4])
    print('ETH buy-and-hold pct',100*(benchmark_end/benchmark_start-1),'USDT',0)
    for side in (1,-1):
        cash=peak=10000.
        max_dd=funding_net=0.
        for month in range(1,6):
            a=stamp(month,calendar.monthrange(2024,month)[1],1)
            b=stamp(month+1,4,1)
            entry=bars[a][0]
            size=math.floor(min(cash*.1/(entry*1.00165),bars[a-MIN][4]*.012)*1000)/1000
            assert size*entry>=5 and size<=bars[b-MIN][4]*.012
            def fill(price,direction):
                rnd=math.ceil if direction>0 else math.floor
                return rnd(price*(1+direction*.00065)*100)/100
            buy=fill(entry,side)
            cash-=size*buy*.001
            day_start=cash
            # Intraminute ordering is unknown. Peak before trough is conservative.
            for t in range(a,b,MIN):
                price,high,low,*_=bars[t]
                if t%(1440*MIN)==0: day_start=cash+side*size*(price-buy)
                if t in rates:
                    transfer=-side*size*marks[t]*rates[t]
                    funding_net+=transfer
                    cash+=transfer
                best,worst=(high,low) if side==1 else (low,high)
                peak=max(peak,cash+side*size*(best-buy))
                adverse=cash+side*size*(worst-buy)
                max_dd=max(max_dd,1-adverse/peak)
                assert adverse>=day_start*.965 and max_dd<.14
            sale=fill(bars[b][0],-side)
            cash+=side*size*(sale-buy)-size*sale*.001
            max_dd=max(max_dd,1-cash/peak)
        print(side,'closed',5,'net %',(cash-10000)/100,'drawdown %',max_dd*100,'funding USDT',funding_net)
if __name__=='__main__': main()
