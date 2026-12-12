"""Prospective survey checks on synthetic data, never the worker DB."""
from dataclasses import replace
import json
import random
import pytest
from ethlab.config import MINUTE, DAY, Rules
from ethlab.db import Store, enc
from ethlab.coverage import (KEY, PATTERNS, SIZE, WINDOWS, EXITS, empty, scan,
                             report, record, poll, process, quote_info, CONTROL, name)

T=20000*DAY
R=Rules()

def book(t, mid=100):
    return dict(t=t,u=t,bid=mid-.01,ask=mid+.01,bq=25,aq=10,
                levels=enc([[[mid-.01,25]],[[mid+.01,10]]]))


def bars(t=T):
    result=[dict(t=t-i*MINUTE,o=100.,h=101.,l=99.,c=100.,v=1.,q=100.,n=10)
            for i in range(241,0,-1)]
    result[-1].update(h=103,c=102,n=50,q=405,v=4)
    return result


def test_grid_and_continuity():
    x=bars()
    q=quote_info(book(T))
    widths, fired=scan(x,q,None)
    assert widths==list(WINDOWS) and len({name(i) for i in range(SIZE)})==96
    assert all(j*len(PATTERNS) in fired for j in range(4))
    del x[-49]
    assert scan(x,q,None)[0]==[5,15]
    assert not scan(x[:-2]+x[-1:],q,None)[0]


def test_only_later_ask_and_future_bid_including_costs():
    s=empty(T)
    assert process(s,book(T),T+500,R,bars(),T)
    assert s["pending"] and not s["due"]
    process(s,book(T+999),T+1200,R,bars(),T)
    assert not s["due"]
    process(s,book(T+1000,101),T+1300,R,bars(),T)
    assert len(s["due"])==4 and s["due"][0]["price"]>101.01
    s=json.loads(enc(s))
    process(s,book(T+MINUTE),T+MINUTE+100,R,bars(T+MINUTE),T)
    assert s["pending"] is None
    assert report(s)["settled"]==0
    process(s,book(T+5*MINUTE+999,101),T+5*MINUTE+999,R,[],T)
    assert not s["rows"]
    process(s,book(T+5*MINUTE+1000,101),T+5*MINUTE+1000,R,[],T)
    assert s["rows"]["0"]["stress"] < s["rows"]["0"]["total"] < 0
    assert report(s)["settled"]==sum(v>0 for v in s["counts"])
    assert s["rows"][str(CONTROL*len(EXITS))]["n"]==1
    assert len(s["due"])==3 and s["scanned"]==2


def test_reboot_invalidates_pending_and_late_quote_cannot_label():
    s=empty(T)
    process(s,book(T),T,R,bars(),T)
    process(s,book(T+10000),T+11000,R,[],T+1)
    assert not s["pending"] and not s["due"] and s["skipped"]==1
    process(s,book(T+MINUTE),T+MINUTE,R,bars(T+MINUTE),T+1)
    process(s,book(T+MINUTE+1000),T+MINUTE+1000,R,[],T+1)
    assert len(s["due"])==4
    process(s,book(T+7*MINUTE),T+7*MINUTE,R,[],T+1)
    assert s["skipped"]==2 and not s["rows"]
    process(s,book(T+8*MINUTE),T+8*MINUTE,replace(R,taker_bps=15),[],T+1)
    assert not s["due"] and not s["rows"]


def test_retirement_and_no_control_retirement():
    s=empty(T)
    for i in range(30):
        t=T+i*DAY
        record(s,dict(ids=[0,CONTROL],h=5,t=t,price=102,stress=103,regime="range"),
               book(t+5*MINUTE),R)
    assert s["rows"]["0"]["state"]=="retired"
    assert s["rows"][str(CONTROL*4)]["state"]=="sample"
    process(s,book(T+31*DAY),T+31*DAY,R,bars(T+31*DAY),T)
    assert 0 not in s["pending"]["groups"][0][1]
    assert 0 in s["pending"]["groups"][1][1]


def test_persist_isolation_and_kill():
    db=Store("sqlite:///:memory:")
    db.set("market_ready",True)
    db.many("INSERT INTO candles VALUES ('1m',?,?,?,?,?,?,?,?)",[list(x.values()) for x in bars()])
    db.sql("INSERT INTO books VALUES (?,?,?,?,?,?,?)",tuple(book(T).values()))
    assert poll(db,T,R,T,lambda:T+13000) is None
    db.set("kill",True)
    assert poll(db,T,R,T,lambda:T+500) is None and not db.get(KEY)
    db.set("kill",False)
    v=poll(db,T,R,T,lambda:T+500)
    assert v["tested"]==96 and v["triggered"]>0 and db.get(KEY+"/view")==v
    assert poll(db,T,R,T,lambda:T+500) is None
    assert not db.get("forward/v1")
    for table in ("accounts","fills","versions","signals","experiments"):
        assert not db.val("SELECT count(*) FROM "+table)
    db.close()


def test_all_mechanisms_reachable():
    rng=random.Random(982)
    seen=set()
    x=bars()[-16:]
    for k in range(5000):
        last=x[-1]["c"]
        c=last+rng.uniform(-.15,.15)
        v=rng.uniform(.1,2)
        x=x[1:]+[dict(t=x[-1]["t"]+MINUTE,c=c,o=last,h=max(c,last)+rng.uniform(0,.2),
                     l=min(c,last)-rng.uniform(0,.2),v=v,q=v*c,n=rng.randint(1,200))]
        v=scan(x,dict(asks=1,share=rng.random(),width=.01),dict(asks=3,width=.02))[1]
        seen.update(PATTERNS[i%len(PATTERNS)] for i in v)
    assert seen==set(PATTERNS)
