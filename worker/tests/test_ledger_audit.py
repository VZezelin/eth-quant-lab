"""Synthetic regression tests. No exchange requests or live ledger writes."""
from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pytest
import requests

from ethlab import worker, research
from ethlab.arena import Arena
from ethlab.config import Rules, START, DAY, MINUTE
from ethlab.db import Store, enc
from ethlab.execution import Account
from ethlab.market import ArchiveLimit
from ethlab.research import HOUR, bulk_available, distinct_trials, perturb
from ethlab.strategy import Spec, rule_key
from ethlab.views import fill_counts, snapshot
from test_core import archived


@pytest.fixture
def ledger():
    db = Store("sqlite:///:memory:")
    yield db
    db.close()


def test_retry_of_minutes_precedes_backlog_after_reopening(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path/"queue.sqlite")
    db = Store(url)
    rules = Rules(archive_jobs_per_hour=1)
    db.enqueue("bars/2019-01-01","archive",["1m","2019-01-01"],1)
    db.enqueue("tape/2019-01-01","archive",["aggTrades","2019-01-01"],100001)
    calls = []
    def fetch(kind,period,max_bytes):
        calls.append(kind)
        if len(calls)==1:
            response=requests.Response()
            response.status_code=404
            raise requests.HTTPError(response=response)
        return archived(range(60))
    monkeypatch.setattr(worker,"download",fetch)
    worker.archive_tick(db, START, rules)
    assert db.val("SELECT error FROM jobs WHERE id='bars/2019-01-01'")=="HTTP_404"
    db.close()
    db = Store(url)
    worker.archive_tick(db, START+5*MINUTE, rules)
    assert calls==["1m"]
    worker.archive_tick(db, START+HOUR, rules)
    assert calls==["1m","1m"]
    assert db.val("SELECT state FROM jobs WHERE id='bars/2019-01-01'")=="done"
    assert db.val("SELECT count(*) FROM candles WHERE tf='1h'")==1
    db.close()


def test_tape_reserve_does_not_burn_slot_or_hide_minutes(ledger,monkeypatch):
    db=ledger
    rules=Rules(archive_jobs_per_hour=1,archive_budget_mb=100)
    db.enqueue("tape/2019-01-01","archive",["aggTrades","2019-01-01"],1)
    db.sql("INSERT INTO archives VALUES ('1m','2018-12','digest',?,1,200000000,0)",(b"",))
    assert worker.archive_capacity(db,rules)["stored_bytes"]==0
    monkeypatch.setattr(worker,"archive_capacity",lambda *a:dict(tape_bytes=0,free_bytes=2000000))
    worker.archive_tick(db, START, rules)
    assert db.get("archive_quota") is None and db.val("SELECT tries FROM jobs")==0
    db.enqueue("bars/2019-01-01","archive",["1m","2019-01-01"],1)
    def too_large(*args):
        raise ArchiveLimit()
    monkeypatch.setattr(worker,"download",too_large)
    worker.archive_tick(db,START,rules)
    assert db.val("SELECT kind FROM events")=="archive_budget"
    assert db.val("SELECT count(*) FROM archives")==1
    assert db.val("SELECT tries FROM jobs WHERE id='tape/2019-01-01'")==0


def test_cumulative_utc_pacing_does_not_create_new_slots():
    for reserved in (0,3,6):
        used=0
        for quarter in range(96):
            t=START+quarter*15*MINUTE
            count=bulk_available(t,96,used,reserved)
            assert count==0 if quarter%8 else 0<count<=8
            used+=count
            assert bulk_available(t,96,used,reserved)==0
        assert used+reserved==96
    assert bulk_available(START+22*HOUR,96,93,3)==0
    assert bulk_available(START+22*HOUR,96,0,3)==8
    assert bulk_available(START,3,0,3)==0


@pytest.mark.parametrize("family",["fibonacci","bollinger","momentum","imbalance"])
def test_neighbors_change_a_used_parameter(family):
    spec=Spec(family,12,48)
    assert rule_key(spec)==rule_key(replace(spec,fast=16))
    variants=[perturb(spec,f,None) for f in (.85,1.,1.15)]
    assert len({rule_key(v) for v in variants})==3
    assert variants[1]==spec
    assert rule_key(Spec("ema"))==rule_key(Spec("ema",gate="trend"))


def test_batch_diversity_and_deterministic_overflow(ledger):
    specs=[Spec("volume_squeeze",f,48) for f in (4,6,8,12)]+[Spec("ema"),Spec("rsi")]
    proposals=[(s.payload(),"seed",None) for s in specs]
    chosen=distinct_trials(ledger,proposals,4)
    assert [s["family"] for s,_,_ in chosen]==["volume_squeeze","volume_squeeze","ema","rsi"]
    assert distinct_trials(ledger,proposals[:4],4)==proposals[:4]


def test_paper_ledger_buckets_and_reported_gate_counts(ledger):
    db=ledger
    for ident,role in [("a","reference"),("b","retired"),("diagnostic/c","diagnostic_done")]:
        db.sql("INSERT INTO accounts VALUES (?,?,?,?)",(ident,role,START,enc(Account().__dict__)))
        db.sql("INSERT INTO fills VALUES (?, ?,0,'buy',100,1,.1,NULL,'test')",(ident,START))
    assert fill_counts(db)==dict(working_fills=1,reference_fills=1,diagnostic_fills=1,unknown_fills=0,fills=2)
    assert fill_counts(db,0,START)["fills"]==0
    db.set("external_reservations",{"sample":dict(day=START//DAY,slots=3)})
    result=dict(passed=False,folds=[dict(net_return=.001,closes=4,drawdown=.01)]*3,
                rules=Rules().json(),stress_return=.002,neighbor_returns=[.01,.02],adjusted_p=.05,
                monte_carlo=dict(drawdown95=.01,lower_return=-.001),walk_forward_positive=1)
    for i,t in enumerate([START-DAY,START]):
        db.sql("INSERT INTO experiments VALUES (?,?,'validation',?,0,1,?)",(str(i),"b",t,enc(result)))
    data=snapshot(db,START)
    assert data["audit"]["failed_checks"]=={"adjusted_p":1,"lower_return":1,"walk_forward":1}
    assert data["audit"]["remaining"]==2 and data["audit"]["tested"]==1
    assert data["counts"]["tested"]==2 and data["counts"]["rejected"]==2


def test_passive_print_cannot_fill_before_order_arrival(ledger):
    r=Rules(latency_ms=500)
    s=Spec("grid",order="limit")
    a=Account(last_signal=START,pending=dict(t=START,kind="limit",side=1,limit=99.,qty=1.,reason="test"))
    def observe(delay,stamp):
        ledger.sql("INSERT INTO tape VALUES (?,?,98,500,1)",(stamp,START+delay))
        b=dict(t=START+stamp,bid=99.,ask=100.,bq=500.,aq=500.)
        Arena.process(ledger,s.id,s,a,.3,"strategy allocation",START,b,r)
    observe(499,1000)
    assert a.qty==0
    observe(1500,2000)
    assert a.qty==1


def test_fresh_worker_resumes_and_finishes_one_batch_only(tmp_path,monkeypatch):
    url="sqlite:///"+str(tmp_path/"audit.sqlite")
    db=Store(url)
    t=START+4*365*DAY
    research.setup(db,t)
    db.set("combination_pilot_v1",True)
    rules=Rules(trials_per_day=96)
    times=np.arange(t-4*365*DAY,t,HOUR)
    x=pd.DataFrame(dict(t=times,c=100.,o=100.,h=101.,l=99.,v=30.,q=3000.,n=100,imb=np.nan))
    monkeypatch.setattr(research,"history",lambda *args:x)
    monkeypatch.setattr("ethlab.screen.bounded_screen",lambda *args:([],dict(variants=0)))
    original=research.run
    def interrupted(*args,**kwargs):
        if db.val("SELECT count(*) FROM experiments WHERE stage='validation'")==1:
            raise InterruptedError
        return original(*args,**kwargs)
    monkeypatch.setattr(research,"run",interrupted)
    with pytest.raises(InterruptedError):
        research.evaluate(db,t,rules,bulk=True)
    key=db.get("research_pending_batch")["batch"]
    saved=db.get("manifest/"+key)
    db.close()
    db=Store(url)
    monkeypatch.setattr(research,"run",original)
    research.evaluate(db,t+15*MINUTE,rules,bulk=True)
    research.evaluate(db,t+30*MINUTE,rules,bulk=True)
    rows=db.rows("SELECT version,result FROM experiments WHERE stage='validation'")
    assert len(rows)==8 and {x["version"] for x in rows}=={Spec(**s).id for s,_,_ in saved}
    assert all(not json.loads(x["result"])["passed"] for x in rows)
    for row in rows:
        result = json.loads(row["result"])
        assert result["search_protocol"] == research.SELECTION
        assert all(f["benchmarks"]["cash"] == 0 and f["benchmarks"]["hold"] < 0
                   for f in result["folds"])
    assert db.get("research_pending_batch") is None
    assert db.val("SELECT count(*) FROM cohorts")==0
    db.close()


def test_counts_only_recorded_statistical_metrics(ledger):
    rows = [dict(ts=START-DAY,result=dict(passed=False)),
            dict(ts=START,result=dict(passed=False,monte_carlo=dict(lower_return=-.2),adjusted_p=.5))]
    from ethlab.views import validation_audit
    audit=validation_audit(ledger,START,rows,96)
    assert audit["history"]==dict(tested=2,lower_observed=1,lower_positive=0,
                                  adjusted_observed=1,adjusted_significant=0,passed=0)
    assert audit["compared"]==0 and audit["failed_checks"]=={}


def test_first_checkpoint_does_not_publish_the_previous_leaders_book():
    started = START+12000
    snap=dict(heartbeat=dict(boot=START),asof=started,stream=dict(t=START+1),
              book=dict(t=START+2),shorts=dict(asof=started),market_ready=False)
    assert not worker.checkpoint_ready(snap,started+1000,START,started)
    snap.update(market_ready=True)
    assert not worker.checkpoint_ready(snap,started+2000,START,started)
    snap.update(stream=dict(t=started+1),book=dict(t=started+2),asof=started+3000)
    assert worker.checkpoint_ready(snap,started+5000,START,started)
    snap.update(market_ready=False)
    assert worker.checkpoint_ready(snap,started+66000,START,started)
    assert not worker.checkpoint_ready(snap,started+66000,START+1000,started)
    assert not worker.checkpoint_ready(snap,started+100000,START,started)


def test_tape_pauses_when_even_smallest_known_file_will_not_fit(ledger):
    ledger.sql("INSERT INTO archives VALUES ('aggTrades','2019-01-01','hash',?,1,6200000,0)",(b"",))
    assert not worker.tape_headroom(ledger,dict(tape_bytes=2237089))
    assert worker.tape_headroom(ledger,dict(tape_bytes=6200000))
