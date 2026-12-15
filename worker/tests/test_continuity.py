"""Regression tests on a fresh synthetic ledger, with no external data access."""
import json
import pytest
from ethlab import worker
from ethlab.arena import Arena, portfolio_metrics, quote
from ethlab.config import DAY, MINUTE, START, Rules
from ethlab.db import Store
from ethlab.research import BASE, HOUR, setup
from ethlab.views import reports, snapshot

T = START+10*DAY


@pytest.fixture
def db():
    d = Store("sqlite:///:memory:")
    setup(d,T-DAY)
    d.set("filters_ready",True)
    d.set("stream",dict(state="connected",t=T-1000))
    d.many("INSERT INTO candles VALUES ('1h',?,100,101,99,100,100,10000,50)",
           [(T-i*HOUR,) for i in range(60,0,-1)])
    yield d
    d.close()


def tick(d,t):
    b=quote(t,dict(lastUpdateId=t,bids=[[99.99,5000]],asks=[[100.01,5000]]))
    Arena().on_book(d,b,Rules(),t,True)


def test_old_order_never_fills_across_unobserved_interval(db):
    tick(db,T)
    assert db.val("SELECT count(*) FROM signals WHERE status='pending'")>0
    tick(db,T+(Rules().max_age_s+1)*1000)
    assert not db.val("SELECT count(*) FROM fills")
    assert db.val("SELECT status FROM signals WHERE version=?",(BASE[1].id,))=="cancelled"


def test_period_drawdown_is_relative_to_period_not_previous_peak(db):
    ident=BASE[1].id
    # Lifetime peak was 10000, yesterday started at 9000 and improved throughout.
    for t,equity in [(T-MINUTE,9000),(T,9000),(T+MINUTE,9100),(T+DAY,8000)]:
        db.sql("INSERT INTO marks VALUES (?,?,?,0,?,?)",(ident,t,equity,equity,1-equity/10000))
    reports(db,T+DAY)
    record=json.loads(db.val("SELECT body FROM reports WHERE kind='daily'"))["ranking"][0]
    assert record["net_return"]==pytest.approx(9100/9000-1)
    assert record["drawdown"]==pytest.approx(0)
    assert record["drawdown_from_account_peak"]==pytest.approx(.1)
    assert portfolio_metrics(db,ident)[0]["drawdown"]==pytest.approx(.2)


def test_saved_state_expires_even_with_running_heartbeat(db):
    tick(db,T)
    db.set("heartbeat",dict(t=T+MINUTE,mode="paper"))
    assert not snapshot(db,T+MINUTE)["market_ready"]
    assert db.get("market_ready") is True


@pytest.mark.parametrize("state",["connected","reconnecting"])
def test_reconnect_cancels_even_short_gap_and_preserves_partial_fills(db,state):
    tick(db,T)
    thin=quote(T+1000,dict(lastUpdateId=T+1000,bids=[[99.99,20]],asks=[[100.01,20]]))
    Arena().on_book(db,thin,Rules(),T+1000,True)
    ident=BASE[1].id
    assert db.val("SELECT status FROM signals WHERE version=?",(ident,))=="partial"
    prior=db.rows("SELECT * FROM fills")
    assert prior
    worker.stream_boundary(db,state,T+1100)
    assert not db.get("market_ready")
    assert db.val("SELECT status FROM signals WHERE version=?",(ident,))=="cancelled"
    assert db.get("stream")==dict(state=state,t=T+1100)
    tick(db,T+2300)
    assert db.rows("SELECT * FROM fills")==prior
    assert json.loads(db.val("SELECT state FROM accounts WHERE id=?",(ident,)))["qty"]>0


def test_stream_transition_rolls_back_as_one_unit(db,monkeypatch):
    tick(db,T)
    def fault(*args):
        raise RuntimeError
    monkeypatch.setattr(db,"event",fault)
    with pytest.raises(RuntimeError):
        worker.stream_boundary(db,"reconnecting",T+100)
    assert db.get("market_ready")
    assert db.get("stream")["state"]=="connected"
    assert db.val("SELECT count(*) FROM signals WHERE status='pending'")>0


def test_exchange_rule_failure_blocks_execution(db,monkeypatch):
    tick(db,T)
    monkeypatch.setattr(worker,"public",lambda *args:dict(serverTime=T))
    monkeypatch.setattr(worker,"now_ms",lambda:T)
    def fail():
        raise TimeoutError
    monkeypatch.setattr(worker,"exchange_rules",fail)
    with pytest.raises(TimeoutError):
        worker.sync_rest(db,T)
    assert not db.get("market_ready") and not db.get("filters_ready")
    tick(db,T+1000)
    assert not db.val("SELECT count(*) FROM fills")
    assert snapshot(db,T+1000)["spot_status"]=="waiting_for_filters"


def test_checkpoint_respects_boot_kill_and_market_age(db):
    tick(db,T)
    db.set("heartbeat",dict(t=T,mode="paper"))
    view=snapshot(db,T+100)
    assert view["spot_status"]=="ready"
    summary=worker.checkpoint_summary(view)
    assert summary["working_fills"]==summary["diagnostic_fills"]==0
    assert summary["book"]==T
    db.set("stream",dict(t=T+1,state="connected"))
    assert snapshot(db,T+200)["spot_status"]=="waiting_for_book"
    db.set("kill",True)
    assert snapshot(db,T+200)["spot_status"]=="paused"


def test_period_drawdown_includes_opening_loss_and_intraperiod_peak(db):
    ident=BASE[1].id
    for i,e in enumerate([10000,9900,10500,10200]):
        db.sql("INSERT INTO marks VALUES (?,?,?,0,?,?)",(ident,T+(i-1)*MINUTE,e,e,.25))
    reports(db,T+DAY)
    body=json.loads(db.val("SELECT body FROM reports WHERE kind='daily'"))
    assert body["ranking"][0]["drawdown"]==pytest.approx(1-10200/10500)
    assert body["ranking"][0]["drawdown_from_account_peak"]==.25
    assert body["drawdown_basis"]=="period_start_and_observed_minute_closes"
    assert portfolio_metrics(db,ident,T,T+MINUTE,report_period=True)[0]["drawdown"]==pytest.approx(.01)


def test_queue_status_does_not_claim_or_spend_a_slot(db):
    db.enqueue("tape/yesterday","archive",["aggTrades","2019-01-10"])
    db.enqueue("bars/yesterday","archive",["1m","2019-01-10"])
    result=worker.archive_status(db,Rules(),T)
    assert result["pending"]==dict(bars=1,tape=1)
    assert result["attempts_this_hour"]==0 and result["tape_allowed"]
    assert db.val("SELECT sum(tries) FROM jobs")==0


def test_trade_only_socket_triggers_depth_watchdog(db,monkeypatch):
    from contextlib import nullcontext
    import threading
    times=iter([T,T,T+31000,T+31001])
    class TradesOnly:
        def recv(self,timeout):
            return json.dumps(dict(stream="ethusdt@trade",data={}))
    stop=threading.Event()
    monkeypatch.setattr(stop,"wait",lambda delay:stop.set())
    monkeypatch.setattr(worker,"STOP",stop)
    monkeypatch.setattr(worker,"now_ms",lambda:next(times))
    monkeypatch.setattr(worker,"connect",lambda *args,**kwargs:nullcontext(TradesOnly()))
    monkeypatch.setattr(worker,"public",lambda *args,**kwargs:[])
    worker.live(db)
    assert db.get("stream")["state"]=="reconnecting"
    assert db.val("SELECT message FROM events WHERE kind='disconnect'")=="TimeoutError"
    assert db.get("market_ready") is False


def test_new_connection_starts_sandbox_from_fresh_baseline(db):
    from ethlab.forward import poll
    def sample(i,epoch):
        t=T+i*10000
        db.sql("INSERT INTO tape VALUES (?,?,100,2,1)",(i,t-50))
        tick(db,t)
        return poll(db,Rules(),epoch,lambda:t+100)
    assert sample(0,T)["warm"]==0
    assert sample(1,T)["warm"]==1
    worker.stream_boundary(db,"connected",T+15000)
    assert sample(2,T+15000)["warm"]==0
    assert sample(3,T+15000)["warm"]==1
