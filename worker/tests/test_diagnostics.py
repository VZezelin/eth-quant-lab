import json

import numpy as np
import pytest

from ethlab.arena import Arena, DIAGNOSTICS, portfolio_metrics, quote, review, start_diagnostics
from ethlab.config import DAY, MINUTE, START, Rules
from ethlab.db import Store
from ethlab.research import BASE, HOUR, SHORT_STUDIES, causal, setup
from ethlab.views import reports, snapshot
from test_core import bars

OPEN = START + 10*DAY
IDENT = "diagnostic/thin_retest-e1f0f03eea13"


@pytest.fixture
def db():
    db = Store("sqlite:///:memory:")
    setup(db, OPEN-1)
    start_diagnostics(db, OPEN-1)
    db.set("filters_ready", True)
    db.many("INSERT INTO candles VALUES ('1h',?,?,?,?,?,?,?,?)",
            ((OPEN+i*HOUR,100,101,99,100,100,10000,50) for i in range(-60,4)))
    # A real synthetic thin-retest trigger in the first complete observation hour.
    db.sql("UPDATE candles SET c=102,h=103,v=300,q=30300 WHERE t=?", (OPEN-6*HOUR,))
    db.sql("UPDATE candles SET c=102,h=103,l=100,q=10100 WHERE t=?", (OPEN,))
    yield db
    db.close()


def tick(db,t,mid=100.,fresh=True):
    book=quote(t,{"lastUpdateId":t,"bids":[[mid-.01,10000]],"asks":[[mid+.01,10000]]})
    # A new process each time forces any position state to be read from storage.
    Arena().on_book(db,book,Rules(),t,fresh)


def state(db):
    return json.loads(db.val("SELECT state FROM accounts WHERE id=?",(IDENT,)))


def test_new_specs_causal_after_gap_and_through_prefix():
    x=bars(400)
    x.loc[250:,"t"]+=HOUR
    for spec in SHORT_STUDIES:
        signal=causal(x,spec)
        np.testing.assert_array_equal(signal[:300],causal(x.iloc[:300],spec))
        assert not signal[250:274].any()
        assert signal.between(0,1).all()


def test_prospective_only_latency_restart_and_reporting(db,capsys):
    tick(db,OPEN-1)
    assert not db.val("SELECT count(*) FROM marks WHERE version=?",(IDENT,))
    tick(db,OPEN)
    assert not state(db)["pending"]
    t=OPEN+HOUR+1000
    tick(db,t)
    assert state(db)["pending"]["side"]==1
    start_diagnostics(db,t)
    assert db.val("SELECT count(*) FROM accounts WHERE role='diagnostic'")==len(DIAGNOSTICS)==2
    assert db.val("SELECT opened FROM accounts WHERE id=?",(IDENT,))==OPEN
    tick(db,t+499)
    assert not state(db)["qty"]
    tick(db,t+500)
    assert state(db)["qty"]>0 and db.get("expiry/"+IDENT)==OPEN+48*HOUR
    tick(db,t+HOUR)
    assert not state(db)["pending"] and state(db)["qty"]>0
    review(db,t+HOUR,Rules())
    lines=[json.loads(line.split(" ",1)[1]) for line in capsys.readouterr().out.splitlines()
           if line.startswith("DIAGNOSTIC_REVIEW")]
    info=[line for line in lines if line["id"]==IDENT][-1]
    assert info["net"]<0 and info["closes"]==0 and info["fees"]>0
    assert info["eth"] is not None and info["usdt"]==0 and info["qualifying"] is False
    reports(db,OPEN+DAY)
    report=json.loads(db.val("SELECT body FROM reports WHERE kind='daily'"))
    assert all(not row["id"].startswith("diagnostic/") for row in report["ranking"])
    counts=snapshot(db,t+HOUR)["counts"]
    assert counts["active"]==0 and counts["diagnostic_fills"]==1
    assert report["fills"]==counts["fills"]


@pytest.mark.parametrize("scenario",["late","gap","prestart","kill","stale"])
def test_no_backfill_or_fake_coverage(db,scenario):
    t=OPEN+HOUR+1000
    if scenario=="late": t+=3*MINUTE
    if scenario=="gap": db.sql("DELETE FROM candles WHERE t=?",(OPEN-3*HOUR,))
    if scenario=="prestart": db.sql("UPDATE accounts SET opened=? WHERE id=?",(OPEN+HOUR,IDENT))
    if scenario=="kill": db.set("kill",True)
    tick(db,t,fresh=scenario!="stale")
    assert state(db)["pending"] is None
    if scenario in ("kill","stale"):
        assert db.val("SELECT count(*) FROM marks")==0
    db.set("kill",False)
    tick(db,t+HOUR)
    assert state(db)["pending"] is None and not state(db)["qty"]


@pytest.mark.parametrize("expire",[False,True])
def test_exit_on_drawdown_or_30_days_is_permanent(db,expire):
    t=OPEN+HOUR+1000
    tick(db,t)
    tick(db,t+1000)
    assert state(db)["qty"]>0
    mid=100. if expire else 72.
    if expire:
        t=OPEN+30*DAY
        db.sql("INSERT INTO candles VALUES ('1h',?,100,101,99,100,100,10000,50)",(t-HOUR,))
    t+=3000
    tick(db,t,mid)
    assert state(db)["halted"] and state(db)["pending"]["side"]==-1
    tick(db,t+1000,mid)
    assert not state(db)["pending"] and state(db)["qty"]<Rules().min_qty
    assert db.val("SELECT role FROM accounts WHERE id=?",(IDENT,))=="diagnostic_done"
    start_diagnostics(db,t+DAY)
    assert db.val("SELECT role FROM accounts WHERE id=?",(IDENT,))=="diagnostic_done"
    assert db.val("SELECT count(pnl) FROM fills WHERE version=?",(IDENT,))==1


def test_intraminute_drawdown_persists_and_stale_quotes_cancel_entry(db):
    # The benchmark must already own ETH when the stale quote cancels orders.
    tick(db,OPEN)
    tick(db,OPEN+1000)
    t=OPEN+HOUR+1000
    tick(db,t)
    tick(db,t+1000, fresh=False)
    assert state(db)["pending"] is None
    tick(db,t+2000)
    assert not state(db)["qty"]
    tick(db,t+3000,90.)
    tick(db,t+4000,100.)
    assert portfolio_metrics(db,BASE[1].id)[0]["drawdown"]>.09


def test_no_promotion_without_prior_holdout_or_with_diagnostic_identity(db,monkeypatch):
    db.sql("UPDATE accounts SET role='challenger' WHERE id IN (?,?)",(BASE[2].id,IDENT))
    metrics=dict(drawdown=.01,net_return=.2,closes=34,sharpe=2.,observed_minutes=43000)
    monkeypatch.setattr("ethlab.arena.portfolio_metrics",lambda *args:(metrics,[]))
    for ident in (IDENT,BASE[2].id):
        db.sql("INSERT INTO experiments VALUES (?,?,'holdout',?,0,1,?)",
               (ident,ident,OPEN-1 if ident==IDENT else OPEN+1,json.dumps({"passed":True})))
    review(db,OPEN+31*DAY,Rules())
    assert not db.val("SELECT id FROM accounts WHERE role='champion'")
    db.sql("UPDATE experiments SET ts=?",(OPEN-1,))
    review(db,OPEN+31*DAY,Rules())
    assert db.val("SELECT id FROM accounts WHERE role='champion'")==BASE[2].id
