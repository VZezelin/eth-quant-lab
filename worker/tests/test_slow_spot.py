"""Fixed low-turnover paper studies and quota tests with synthetic candles."""
import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from ethlab.arena import diagnostic_target, start_diagnostics
from ethlab.config import DAY, START, Rules
from ethlab.db import Store
from ethlab.execution import Account, plan
from ethlab.research import BASE, HOUR, SLOW_STUDIES, WARM, causal, evaluate, setup
from ethlab.strategy import slow_event
from ethlab.views import reports, snapshot


def fixture():
    rng = np.random.default_rng(11221)
    c = 1500 * np.exp(rng.normal(0, .007, 3500).cumsum())
    return pd.DataFrame(dict(t=START+np.arange(len(c))*HOUR, c=c, o=c,
                             h=c*1.001, l=c*.996, v=rng.lognormal(size=len(c))))


@pytest.mark.parametrize("s", SLOW_STUDIES)
def test_duration_spacing_restart_and_lookahead(s):
    x = fixture()
    for scale in (1., .85, 1.15):
        spec = replace(s, fast=round(s.fast*scale))
        entries = np.flatnonzero(slow_event(x, spec))
        assert len(entries) > 3
        assert np.min(np.diff(entries)) > spec.fast + 6
        expected = np.zeros(len(x))
        for pos in entries:
            expected[pos:pos+spec.fast] = 1
        result = causal(x, spec)
        np.testing.assert_array_equal(expected, result)
        pd.testing.assert_series_equal(result.iloc[:2200], causal(x.iloc[:2200], spec))
        pos = entries[-2] + spec.fast - 1
        assert causal(x.iloc[pos-WARM:pos+1], spec).iloc[-1] == result.iloc[pos] == 1
        broken = x.drop(entries[1]-1)
        assert not causal(broken, spec).loc[entries[1]]
        assert causal(broken, spec).loc[entries[1]:].equals(causal(x.loc[entries[1]:], spec))


@pytest.mark.parametrize("s", SLOW_STUDIES)
def test_slow_paper_clock_and_no_topup(s):
    db = Store("sqlite:///:memory:")
    bars = fixture()
    k = np.flatnonzero(slow_event(bars, s))[1]
    latest = int(bars.t.iloc[k])
    opened = latest+1000
    setup(db, opened)
    start_diagnostics(db, opened)
    start_diagnostics(db, opened+HOUR)
    row = db.row("SELECT * FROM accounts WHERE id=?", ("diagnostic/"+s.id,))
    assert row["opened"] == opened and row["role"] == "diagnostic"
    r = Rules()
    a = Account()
    now = latest + HOUR
    x = bars.iloc[:k+1]
    def target(t, data=x, account=row):
        return diagnostic_target(db,account,s,a,data,int(data.t.iloc[-1]),t,100.,r)
    assert target(now, account=dict(row, opened=now)) == 0
    assert target(now+3*60_000) == 0
    assert target(now) == 1
    assert db.get("expiry/"+row["id"]) == latest+s.fast*HOUR
    a.qty, a.cash, a.cost = 20., 8000., 2000.
    assert plan(a,.35,100.,now,s,"strategy allocation",r) is None
    assert plan(a,0.,100.,now,s,"daily loss",r)["side"] == -1
    assert target(now+(s.fast-1)*HOUR, bars.iloc[:k+s.fast]) == 1
    assert target(now+s.fast*HOUR, bars.iloc[:k+s.fast+1]) == 0
    assert snapshot(db, now)["counts"]["active"] == 0
    reports(db, now+DAY)
    report = json.loads(db.val("SELECT body FROM reports WHERE kind='daily'"))
    assert not any(r["id"].startswith("diagnostic/") for r in report["ranking"])
    db.close()


def test_resume_with_exhausted_quota_and_external_reservation(monkeypatch):
    # This worker has 96 completed validations and a three-slot reservation tomorrow.
    day = 20800 * DAY
    db = Store("sqlite:///:memory:")
    setup(db, day)
    db.set("combination_pilot_v1", True)
    db.many("INSERT INTO experiments VALUES (?,?,'validation',?,0,1,'{}')",
            [(str(i), "existing-"+str(i), day, ) for i in range(96)])
    rules = Rules(trials_per_day=96)
    monkeypatch.setattr("ethlab.research.history", lambda *args: pytest.fail("daily quota exhausted"))
    evaluate(db, day, rules, bulk=True)
    assert db.get("research_pending_batch") is None
    # Stop before the first run and verify the durable proposal order without any returns.
    times = np.arange(day-4*365*DAY, day, HOUR)
    x = pd.DataFrame(dict(t=times, c=100., o=100., h=101., l=99., v=30., imb=np.nan))
    monkeypatch.setattr("ethlab.research.history", lambda *args: x)
    monkeypatch.setattr("ethlab.screen.bounded_screen", lambda *args: ([], {"variants":0}))
    db.many("INSERT INTO experiments VALUES (?,?,'benchmark',?,0,1,'{}')",
            [("bench/"+s.id, s.id, day) for s in BASE])
    def stop(*args,**kwargs):
        raise InterruptedError
    monkeypatch.setattr("ethlab.research.run",stop)
    for t in (day+DAY, day+DAY+HOUR):
        with pytest.raises(InterruptedError):
            evaluate(db, t, rules, bulk=True)
        key = db.get("research_pending_batch")["batch"]
        batch = db.get("manifest/"+key)
        assert len(batch)==8
        assert [row[0]["family"] for row in batch[:3]]==[s.family for s in SLOW_STUDIES]
        assert all(row[1]=="slow_spot_v1" for row in batch[:3])
        assert db.get("outside_trials")==99
    db.close()


def test_queue_status_is_separate_from_diagnostic_outcomes():
    db = Store("sqlite:///:memory:")
    setup(db, START)
    start_diagnostics(db, START)
    for i, s in enumerate(SLOW_STUDIES[:2]):
        db.sql("INSERT INTO experiments VALUES (?,?,'validation',?,0,1,?)",
               (str(i),s.id,START,json.dumps({"passed":i==0})))
    view = snapshot(db, START)
    assert [view["slow_validation"]["diagnostic/"+s.id] for s in SLOW_STUDIES] == [
        "passed","rejected","queued"]
    assert view["counts"]["active"] == 0
    db.close()


@pytest.mark.parametrize("s", SLOW_STUDIES)
def test_spot_lifecycle_fills_only_on_later_books(s):
    from ethlab.arena import Arena, quote
    bars = fixture()
    k = np.flatnonzero(slow_event(bars, s))[1]
    now = int(bars.t.iloc[k])+HOUR
    db = Store("sqlite:///:memory:")
    setup(db, now-5000)
    start_diagnostics(db, now-5000)
    db.set("filters_ready",True)
    sample = bars.iloc[k-WARM:k+s.fast+1]
    db.many("INSERT INTO candles VALUES ('1h',?,?,?,?,?,?,?,?)",
            [(int(x.t),x.o,x.h,x.l,x.c,x.v,x.c*x.v,100) for x in sample.itertuples()])
    ident = "diagnostic/"+s.id
    def tick(t):
        b = quote(t,dict(lastUpdateId=t, bids=[[1499.99,5000]], asks=[[1500.01,5000]]))
        Arena().on_book(db,b,Rules(),t,True)
        return db.rows("SELECT * FROM fills WHERE version=? ORDER BY t",(ident,))
    assert not tick(now)
    assert not tick(now+499)
    assert tick(now+500)[0]["side"]=="buy"
    exit_at = now + s.fast*HOUR
    assert len(tick(exit_at-HOUR))==1
    assert len(tick(exit_at))==1
    fills = tick(exit_at+500)
    assert len(fills)==2 and fills[1]["side"]=="sell" and fills[1]["pnl"]<0
    assert all(f["fee"]>0 for f in fills)
    assert fills[1]["t"]-fills[0]["t"]==s.fast*HOUR
    db.close()
