from dataclasses import replace
import pytest
from ethlab import coverage, shorts
from ethlab.db import Store
from test_coverage import T, MINUTE, book, bars, R as BASE_RULES
R=replace(BASE_RULES,trials_per_day=96)


def decline():
    x=bars()
    x[-1].update(h=101,l=97,c=98,q=393)
    return x


def test_directional_scan_and_book_mirror():
    q=book(T)
    assert coverage.quote_info(q,-1)["share"] == pytest.approx(1-coverage.quote_info(q)["share"])
    x=decline()
    assert 0 in coverage.scan(x,coverage.quote_info(q,-1),None,-1)[1]
    assert 0 not in coverage.scan(x,coverage.quote_info(q),None)[1]
    assert 0 not in coverage.scan(bars(),coverage.quote_info(q,-1),None,-1)[1]
    assert len({coverage.name(i,-1) for i in range(96)})==96


@pytest.mark.parametrize("px,win", [(98,True),(100,False),(102,False)])
def test_bearish_labels_are_after_costs(px,win):
    s=dict(coverage.empty(T),side=-1)
    coverage.process(s,book(T),T,R,decline(),T)
    coverage.process(s,book(T+10000),T+10000,R,[],T)
    assert s["due"][0]["price"]<99.99
    t=T+10000+5*MINUTE
    coverage.process(s,book(t,px),t,R,[],T)
    v=s["rows"]["0"]
    assert (v["total"]>0)==win and v["stress"]<v["total"]
    assert v["total"]==pytest.approx(1-coverage.reference(book(t,px),1,R)/coverage.reference(book(T),-1,R))


def candidate():
    a=shorts.slot(0,T,100,R)
    assert not shorts.advance(a,book(T),T,R,True,0)
    assert not shorts.advance(a,book(T+499),T+501,R,False,0)
    e=shorts.advance(a,book(T+10000),T+10100,R,False,0)
    assert e["price"]<99.99 and e["side"]=="sell short" and a["qty"]>0
    assert a["stress"]<a["net"]<0 and a["balance"]<10000
    return a,e


@pytest.mark.parametrize("price,profit",[(98,True),(101,False)])
def test_short_paper_exit(price,profit):
    a,e=candidate()
    assert shorts.advance(a,book(T+20000,price),T+20000,R,False,0) is None
    f=shorts.advance(a,dict(book(T+30000,price),aq=100),T+30000,R,False,0)
    assert f["side"]=="buy to cover" and f["price"]>price+.01
    assert (f["pnl"]>0)==profit
    assert f["pnl"]==pytest.approx((e["price"]-f["price"])*e["qty"]-e["fee"]-f["fee"])
    assert a["closes"]==1 and a["qty"]==0 and a["net"]==pytest.approx(f["pnl"]/10000)


def test_partial_cover_and_daily_pause():
    a,e=candidate()
    t=T+20000
    shorts.advance(a,book(t,98),t,R,False,0)
    t+=10000
    first=shorts.advance(a,dict(book(t,98),aq=6),t,R,False,0)
    assert 0<a["qty"]<e["qty"] and first["pnl"] is None
    t+=10000
    f=shorts.advance(a,dict(book(t,98),aq=100),t,R,False,0)
    assert first["qty"]+f["qty"]==pytest.approx(e["qty"])
    assert f["pnl"]==pytest.approx(a["balance"]-10000)
    a["balance"]=9950
    shorts.advance(a,book(t+20*MINUTE,98),t+20*MINUTE,replace(R,daily_loss=.003),True,0)
    assert a["blocked"] and a["pending"] is None


def test_post_boot_no_phantom_entry_or_ledger_overlap():
    db=Store("sqlite:///:memory:")
    db.set("market_ready",True)
    db.many("INSERT INTO candles VALUES ('1m',?,?,?,?,?,?,?,?)",[list(x.values()) for x in decline()])
    db.many("INSERT INTO candles VALUES ('1h',?,?,?,?,?,?,?,?)",
            [(T-i*60*MINUTE,100,101,99,100,1,100,1) for i in range(1,26)])
    for t in (T,T+10000):
        db.sql("INSERT INTO books VALUES (?,?,?,?,?,?,?)",tuple(book(t).values()))
    db.set("kill",True)
    assert shorts.poll(db,T,R,T,lambda:T+100) is None
    db.set("kill",False)
    assert not shorts.poll(db,T,R,T,lambda:T+13000)
    x=shorts.poll(db,T,R,T,lambda:T+100)
    assert len(x["active"])==8 and x["active"][0]["triggers"]==1 and not x["recent"]
    y=shorts.poll(db,T+10000,R,T+1,lambda:T+11000)
    assert not y["recent"]
    assert not db.get("forward/v1") and not db.get(coverage.KEY)
    assert not db.val("SELECT count(*) FROM fills")
    assert db.get(shorts.KEY+"/survey")["tested"]==96
    db.close()


@pytest.mark.parametrize("qty", [0.0035000000000000586, 0.003500000000000031, 0.0036000000000000476])
def test_cover_roundoff_after_partial_fills(qty):
    a = shorts.slot(0, T, 1480, R)
    a.update(qty=qty, opening=1480., before=10000., before_qty=qty, entered=T)
    q = book(T+10000, 1473.55)
    fill = shorts.execute(a, q, q["t"], R, False, T, "price_or_time")
    assert fill["qty"] == pytest.approx(qty)
    assert fill["pnl"] == pytest.approx((1480.-fill["price"])*qty-fill["fee"])
    assert a["qty"] == 0 and a["closes"] == 1
    assert shorts.execute(a, q, q["t"], R, False, T, "price_or_time") is None
    assert a["closes"] == 1


def test_cover_preserves_liquidity_and_real_minimum():
    a = shorts.slot(0, T, 1480, R)
    a.update(qty=.01, opening=1480., before=10000., before_qty=.01, entered=T)
    q = book(T+10000, 1473.55)
    assert not shorts.execute(a, dict(q, aq=.1), q["t"], R, False, T, "exit")
    assert a["qty"] == .01 and not a["closes"]
    fill = shorts.execute(a, dict(q, aq=.7), q["t"], R, False, T, "exit")
    assert fill["pnl"] is None and fill["qty"] <= .7 * R.participation
    assert a["qty"]*fill["price"] >= R.min_notional
    assert not shorts.execute(a, book(T+20000, 1000), T+20000, R, False, T, "exit")
    assert shorts.execute(a, q, q["t"], R, False, T, "exit")["pnl"] is not None
    assert not a["qty"] and a["closes"] == 1
