import contextlib
import hashlib
import io
import json
import os
import zipfile
from dataclasses import replace
import numpy as np
import pandas as pd
import pytest
from ethlab.config import DAY,MINUTE,START,Rules
from ethlab.db import Store,enc
from ethlab.market import archive_url,candle,df,history,ms,public,rollup,save_archive
from ethlab.execution import Account,fill,plan,simulate,stats
from ethlab.strategy import FAMILIES,Spec,candidates,fit_model,targets
from ethlab.arena import Arena,quote
from ethlab.research import BASE,HOUR,bootstrap,causal,setup
from ethlab.views import snapshot

@pytest.fixture
def db():
    obj=Store("sqlite:///:memory:")
    yield obj
    obj.close()

def bars(n=440,tf=HOUR):
    t=START+np.arange(n)*tf
    p=100+np.sin(np.arange(n)/8)*5+np.arange(n)*.003
    return df(zip(t,p,p+1,p-1,p+.1,np.full(n,2000),2000*p,np.full(n,8)))

def test_public_only():
    for name in ("order","account","userDataStream","https://example.com","../order"):
        with pytest.raises(ValueError): public(name)
    assert "spot/monthly/klines/ETHUSDT/1m" in archive_url("1m","2019-01")
    with pytest.raises(ValueError): archive_url("futures","2019-01")
    assert ms(1735689600000000)==1735689600000

def test_exchange_filters_fractional_and_settings():
    r=Rules.load({"max_qty":5275.26524541,"taker_bps":7.5})
    assert r.max_qty==5275.26524541 and r.taker_bps==7.5
    for data in ({"max_position":1.2},{"latency_ms":1.2},{"tick":float("nan")},{"x":1},{"max_active":True}):
        with pytest.raises(ValueError):Rules.load(data)

def archived(minutes):
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,"w") as z:
        z.writestr("sample.csv","".join(f"{START+i*MINUTE},100,102,98,101,4,{START+(i+1)*MINUTE-1},402,6,3,300,0\n" for i in minutes))
    data=raw.getvalue();return data,hashlib.sha256(data).hexdigest()

def test_archive_integrity_gap_and_resampling(db):
    data,sha=archived([*range(60),*range(61,120)])
    with pytest.raises(ValueError):save_archive(db,"1m","2019-01-01",data,"0"*64)
    out=save_archive(db,"1m","2019-01-01",data,sha)
    assert out["rows"]==119 and out["gaps"]==1440-119
    save_archive(db,"1m","2019-01-01",data,sha)
    assert len(history(db,"1h",START,START+2*HOUR))==1
    five=history(db,"5m",START,START+2*HOUR)
    assert len(five)==23 and five.v.iloc[0]==20
    duplicate,badsha=archived([0,0])
    with pytest.raises(ValueError): save_archive(db,"1m","2019-01-01",duplicate,badsha)

def test_whitelist_and_prospective_features():
    x=bars()
    for name in FAMILIES:
        w=fit_model(x.iloc[:260],12,48) if name=="ml" else ()
        s=Spec(name,weights=w)
        left=targets(x.iloc[:300],s)
        right=targets(x,s).iloc[:300]
        np.testing.assert_array_equal(left.to_numpy(),right.to_numpy())
        assert left.between(0,1).all()
    with pytest.raises(ValueError):Spec("__import__")
    with pytest.raises(TypeError):Spec(**{"family":"ema","expression":"unknown"})
    assert targets(x,Spec("imbalance")).sum()==0
    assert targets(x.assign(imb=.8),Spec("imbalance")).sum()>0

def test_gap_restarts_feature_window():
    x=bars(80);x.loc[60:,"t"]+=HOUR
    s=Spec("sma",4,32)
    assert not causal(x,s).iloc[60:].any()

def test_generation_and_bounds():
    x=bars();seed=list(candidates(3,[],x,6));assert len({s.id for s,_,_ in seed})==6
    follow=list(candidates(4,[(s,0.1*i) for i,(s,_,_) in enumerate(seed)],x,6))
    assert {m for _,m,_ in follow}=={"bayesian","genetic","family_exploration"}
    assert [s.id for s,_,_ in follow]==[s.id for s,_,_ in candidates(4,[(s,.1*i) for i,(s,_,_) in enumerate(seed)],x,6)]

def test_spot_fills_fee_inventory_tick_latency():
    r=Rules();a=Account();s=Spec("ema")
    p=plan(a,.5,101.1,5000,s,"strategy allocation",r)
    assert fill(a,p,5001,101,101.2,20,r) is None
    f=fill(a,p,6000,101,101.2,20,r)
    assert f["side"]=="buy" and f["qty"]<=20*r.participation+1e-12 and f["fee"]>0 and a.cash>=0
    assert f["price"]>=101.2 and abs(f["qty"]/r.step-round(f["qty"]/r.step))<1e-6
    sell=plan(a,0,101.1,7000,s,"daily loss",r)
    assert sell and sell["kind"]=="market"
    f2=fill(a,sell,8000,101,101.2,10000,r)
    assert f2["pnl"]<0 and a.qty<r.min_qty and a.cash<10000

def test_passive_fill_requires_trade_through():
    r=Rules();a=Account();p=plan(a,.2,100,1000,Spec("grid",order="limit"),"strategy allocation",r)
    assert fill(a,p,4000,99,101,100,r,low=p["limit"],high=102) is None
    f=fill(a,p,4000,99,101,100,r,low=98,high=102,maker_volume=12)
    assert 0<f["qty"]<=12*r.participation+1e-12 and p["qty"]>0

def test_simulation_cannot_fill_signal_bar_or_next_open_before_latency():
    x=bars(24)
    m,c,f=simulate(x,np.ones(len(x)),Spec("hold"),Rules(),benchmark=True)
    assert f and f[0]["t"]>=START+2*HOUR and m["fees"]>0
    n,_,cash=simulate(x,np.zeros(len(x)),Spec("cash"),Rules(),benchmark=True)
    assert n["pnl"]==0 and cash==[] and len(c)==len(x)

@pytest.mark.parametrize("drop,reason", [(12, "daily loss"), (45, "maximum drawdown")])
def test_persistent_risk_exit_keeps_its_original_latency(drop, reason):
    x = bars(9).assign(o=100., c=100., v=10000.)
    x.loc[3:, ["o", "c"]] = 100. - drop
    _, _, fills = simulate(x, np.ones(len(x)), Spec("ema"), Rules())
    assert [f["side"] for f in fills] == ["buy", "sell"]
    assert fills[-1]["reason"] == reason
    assert fills[-1]["signal_t"] == START + 4*HOUR - 1
    assert fills[-1]["t"] == START + 5*HOUR
    assert fills[-1]["pnl"] < 0

def test_paper_forced_exit_supersedes_passive_sale(db):
    rules = Rules()
    s = Spec("grid", order="limit")
    a = Account(cash=9000, qty=10, cost=1000)
    a.pending = plan(a, .05, 100., START, s, "strategy allocation", rules)
    book = dict(t=START+1000, bid=99.99, ask=100.01, bq=2000., aq=2000.)
    Arena.process(db, s.id, s, a, 0., "daily loss", START, book, rules)
    assert a.pending["kind"] == "market" and a.pending["qty"] == 10
    book["t"] += rules.latency_ms
    Arena.process(db, s.id, s, a, 0., "daily loss", START, book, rules)
    assert a.pending is None and a.qty == 0
    assert db.val("SELECT count(*) FROM fills") == 1

def test_risk_and_monte_carlo():
    a=Account();r=Rules()
    assert a.risk(START,100,0,r,1)[0]==r.max_position
    a.cash=9500;assert a.risk(START+1,100,0,r,1)[0]==0
    assert a.risk(START+DAY,100,0,r,1)[0]>0
    a.cash=8000;assert a.risk(START+DAY+1,100,0,r,1)[0]==0 and a.halted
    sample=[.01,-.012,.005,-.004]*30
    assert bootstrap(sample,8)==bootstrap(sample,8) and 0<bootstrap(sample,8)["p"]<=1

def test_atomic_paper_restart_and_stale_protection(tmp_path):
    url="sqlite:///"+str(tmp_path/"ledger.sqlite");r=Rules();t=START+12*DAY
    with contextlib.closing(Store(url)) as d:
        setup(d,t);d.set("filters_ready",True)
        x=bars(200);x.t=t-HOUR*(np.arange(200)[::-1]+1)
        d.many("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?)",(("1h",*z) for z in x.itertuples(index=False,name=None)))
        def depth(ts,u):
            return quote(ts,{"bids":[[100,5000]],"asks":[[101,5000]],"lastUpdateId":u})
        arena=Arena()
        arena.on_book(d,depth(t,1),r,t+90000,True)
        assert d.val("SELECT count(*) FROM fills")==0
        arena.on_book(d,depth(t+1000,2),r,t+1000,True)
        assert d.val("SELECT count(*) FROM fills")==0
        arena.on_book(d,depth(t+3000,3),r,t+3000,True)
        pre=d.rows("SELECT * FROM fills");assert pre
    with contextlib.closing(Store(url)) as d:
        Arena().on_book(d,depth(t+3001,3),r,t+3001,True)
        assert d.rows("SELECT * FROM fills")==pre
        d.set("kill",True);Arena().on_book(d,depth(t+7000,4),r,t+7000,True)
        assert d.rows("SELECT * FROM fills")==pre
        assert len(snapshot(d)["accounts"])==3

def test_lease_recovery_and_transaction_rollback(db):
    db.enqueue("x","archive",[]);assert db.claim(1000,1)["id"]=="x"
    assert db.claim(1500,1) is None
    assert db.claim(2001,1)["tries"]==1
    with pytest.raises(RuntimeError),db.tx():db.set("x",3);raise RuntimeError()
    assert db.get("x") is None

@pytest.mark.skipif(not os.getenv("LAB_TEST_POSTGRES"),reason="Requires dedicated PostgreSQL")
def test_postgres_transactions_and_numeric_projection():
    import uuid
    prefix="test/"+uuid.uuid4().hex
    with contextlib.closing(Store(os.environ["LAB_TEST_POSTGRES"])) as d:
        with d.tx():d.set(prefix,{"a":2})
        assert d.get(prefix)=={"a":2}
        assert json.loads(enc(d.val("SELECT SUM(v) FROM (VALUES (1::bigint),(3::bigint)) AS foo(v)")))==4
        d.sql("DELETE FROM kv WHERE k=?",(prefix,))

def test_cold_archive_must_match_saved_manifest(monkeypatch):
    from ethlab.market import archive_bytes
    import pytest
    db = Store("sqlite:///:memory:")
    data, sha = archived([0, 1, 2])
    save_archive(db, "1m", "2019-01-01", data, sha)
    db.sql("UPDATE archives SET data=?", (b"",))
    monkeypatch.setattr("ethlab.market.download", lambda *_: (data, sha))
    assert archive_bytes(db, "1m", "2019-01-01") == data
    monkeypatch.setattr("ethlab.market.download", lambda *_: (data, "other"))
    with pytest.raises(ValueError):
        archive_bytes(db, "1m", "2019-01-01")
    db.close()
