"""Offline tests use synthetic observations only. They never enter a live ledger."""
import json
import random

import pytest

from ethlab.config import DAY, Rules
from ethlab.db import Store, enc
from ethlab.forward import (KEY, VIEW, HOUR, initialise, observe, replenish, advance, poll,
                            ticket, features, FAMILIES, FILTERS)

T = 20000*DAY
R = Rules(trials_per_day=96)


def book(i, px=100., qty=5000):
    t = T + 10000*i
    return dict(t=t,u=i+1,bid=px-.01,ask=px+.01,bq=qty,aq=qty,
                levels=enc([[[px-.01,qty]],[[px+.01,qty]]]))


def flow(i):
    return dict(lo=i,hi=i,n=1,tick=book(i)["t"]-100,buy=3.,vol=5.,dollars=500.)


def test_draw_is_unique_and_has_no_same_family_clones():
    s = initialise(2026)
    seen = set()
    for day in range(14):
        replenish(s,T+day*DAY,100.,R)
        assert len({a["family"] for a in s["active"]}) == len(s["active"])
        for a in s["active"]:
            assert a["id"] not in seen
            seen.add(a["id"])
            s["archive"].append(a)
        s["active"] = []
        s = json.loads(enc(s))
    assert len(seen) == len(FAMILIES)*len(FILTERS)-3
    s = initialise(42)
    s["archive"] = [dict(id="a",family="ask_vacuum",net=-.01)]*2
    replenish(s,T,100.,R)
    assert not any(a["family"] == "ask_vacuum" for a in s["active"])
    tiny = initialise(42)
    replenish(tiny,T,100.,Rules(trials_per_day=2))
    assert len(tiny["active"]) == 2


def test_account_latency_partial_sells_costs_and_cooldown():
    a = ticket("bid_reload","pace",T,100,.1)
    assert not advance(a,book(0),T,R,True,0.)
    assert not advance(a,dict(book(1),t=T+499),T+1000,R,False,0.)
    f = advance(a,book(1),T+10500,R,False,0.)
    assert f["side"]=="buy" and f["t"] > f["signal_t"] and f["price"] > 100.01
    assert a["stress"] < a["net"] < 0
    assert a["fees"] > 0 and a["account"]["cash"] > 8999
    advance(a,book(2,102),T+20000,R,False,0.)
    f = advance(a,book(3,102,10),T+30000,R,False,0.)
    assert f["pnl"] is None and a["pending"]["side"] == -1
    f = advance(a,book(4,102),T+40000,R,True,0.)
    assert f["pnl"]>0 and a["closes"]==1 and a["wins"]==1 and a["net"]>0
    assert not a["pending"] and a["hold"] == pytest.approx(.002)


def test_restart_and_stale_orders():
    s = initialise(24)
    for i in range(18):
        observe(s,book(i),flow(i),T+10000*i,R)
        s = json.loads(enc(s))
    assert s["observed"]==17 and len(s["samples"])==16
    assert all(not a["fills"] for a in s["active"])
    advance(s["active"][0],book(17),T+170000,R,True,0.)
    assert s["active"][0]["pending"]
    assert observe(s,book(17),flow(17),T+170002,R)==[]
    assert observe(s,book(19),flow(19),T+190000,R)==[]
    assert not s["samples"] and not s["active"][0]["pending"]
    observe(s,book(28),flow(28),T+280000,R)
    assert s["breaks"] == 2


def test_control_boundaries_and_isolated_storage():
    db=Store("sqlite:///:memory:")
    db.set("market_ready",True)
    db.set("filters_ready",True)
    db.set("stream",{"state":"connected"})
    for i in range(1,26):
        db.sql("INSERT INTO candles VALUES ('1h',?,100,100,100,100,1,100,1)",(T-i*HOUR,))
    for i in range(20):
        q=book(i)
        db.sql("INSERT INTO books VALUES (?,?,?,?,?,?,?)",tuple(q.values()))
        db.sql("INSERT INTO tape VALUES (?,?,100,1,0)",(i,q["t"]-100))
        if i==0:
            assert poll(db,R,T+100,lambda:T+200) is None
            assert poll(db,R,T,lambda:T+13000) is None
            assert db.get(KEY) is None
        v = poll(db,R,T,lambda:q["t"]+150)
        assert v["registered"]==8
        assert poll(db,R,T,lambda:q["t"]+300) is None
    assert v["warm"]==16
    db.set("kill",True)
    poll(db,R,T,lambda:q["t"]+500)
    assert db.get(VIEW)["warm"]==0
    for name in ("accounts","versions","signals","experiments","fills","marks"):
        assert not db.val("SELECT count(*) FROM "+name)
    db.close()


def test_fresh_confirmation_and_rejection():
    s=initialise(123)
    observe(s,book(0),flow(0),T,R)
    first=s["active"][0]
    first.update(coverage=30*DAY,closes=20,triggers=20)
    first["account"]["cash"]=10100.
    second=s["active"][1]
    second["account"]["cash"]=9800.
    observe(s,book(1),flow(1),T+10000,R)
    assert {a["stop"] for a in s["archive"]} == {"drawdown","repeat"}
    confirm=next(a for a in s["active"] if a["phase"]=="confirm")
    assert confirm["id"]==first["id"] and confirm["net"]==0 and not confirm["closes"]
    assert confirm["start"]==T+10000 and len(s["active"])==7
    assert second["id"] not in {a["id"] for a in s["active"]}


def test_all_signals_reachable_on_synthetic_flow():
    rng=random.Random(447)
    reached=set()
    rows=[]
    px=100
    for i in range(3800):
        prev=px
        px*=1+rng.uniform(-.001,.001)
        n=rng.randint(3,120)
        qty=rng.uniform(5,90)
        rows.append(dict(prev=prev,mid=px,n=n,vol=qty,buy=qty*rng.random(),
                         dollars=px*qty,bid5=rng.uniform(5,200),ask5=rng.uniform(5,200),front=rng.random()))
        if len(rows)>=16:
            flags,gates=features(rows[-16:])
            reached.update(k for k,v in flags.items() if v and any(gates.values()))
    assert reached==set(FAMILIES)
