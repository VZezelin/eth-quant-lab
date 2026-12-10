import json
import numpy as np
import pandas as pd
from ethlab.config import DAY,MINUTE,START,Rules
from ethlab.db import Store,enc
from ethlab.market import save_archive,seed_archives
from ethlab.research import BASE,HOUR,HOLDOUT,setup,open_holdouts
from ethlab.bookstudy import control_start
from ethlab.gaps import reconcile
from ethlab.arena import review
from test_core import archived

def test_missing_minutes_only_use_returned_exchange_rows(monkeypatch):
    d=Store("sqlite:///:memory:")
    data,sha=archived([0,1,3,4]);save_archive(d,"1m","2019-01-01",data,sha)
    assert d.val("SELECT count(*) FROM gaps")==2
    def public(endpoint,**params):
        t=params["startTime"]
        if t==START+2*MINUTE:return [[t,100,102,99,100,4,t+MINUTE-1,400,2]]
        return []
    monkeypatch.setattr("ethlab.gaps.public",public)
    for _ in range(5):reconcile(d,START+5*DAY)
    assert d.val("SELECT found FROM gaps WHERE status='recovered'")==1
    assert d.val("SELECT found FROM gaps WHERE status='unavailable'")==0
    assert d.val("SELECT count(*) FROM candles WHERE tf='1m'")==1
    d.close()

def test_archive_job_calendar_idempotence():
    d=Store("sqlite:///:memory:");t=START+34*DAY
    seed_archives(d,t);n=d.val("SELECT count(*) FROM jobs");seed_archives(d,t)
    assert n==d.val("SELECT count(*) FROM jobs")
    assert d.val("SELECT count(*) FROM jobs WHERE id='bars/2019-01'")==1
    d.close()

def test_single_use_control_and_denial(monkeypatch):
    d=Store("sqlite:///:memory:");s=BASE[2];now=START+3*365*DAY
    setup(d,now);a=now-HOLDOUT
    d.sql("INSERT INTO cohorts VALUES (?,?,?,?,0)",(a,now,enc([s.id]),a-1))
    x=pd.DataFrame({"t":np.arange(a-200*HOUR,now,HOUR)})
    calls=[]
    def simulate(x,s,l,r,rules,bench=False):
        calls.append(s.id)
        return {"net_return":-.02,"drawdown":.03,"closes":8,"daily_returns":[-.001]*80},[],[]
    monkeypatch.setattr("ethlab.research.history",lambda *args:x)
    monkeypatch.setattr("ethlab.research.run",simulate)
    open_holdouts(d,now,Rules());first=len(calls);open_holdouts(d,now+DAY,Rules())
    assert first==4 and len(calls)==first and d.val("SELECT used FROM cohorts")==1
    assert d.val("SELECT count(*) FROM experiments WHERE stage='holdout'")==1
    assert d.val("SELECT count(*) FROM accounts WHERE role='challenger'")==0
    window=d.get("book_study")
    assert control_start(d,window["start"])==window["end"]
    d.close()

def test_sparse_paper_cannot_become_champion(monkeypatch):
    d=Store("sqlite:///:memory:");t=START+100*DAY;setup(d,START)
    d.sql("UPDATE accounts SET role='challenger' WHERE id=?",(BASE[2].id,))
    monkeypatch.setattr("ethlab.arena.portfolio_metrics",lambda *a:({"drawdown":.02,"net_return":.12,"closes":30,"sharpe":1.4,"observed_minutes":21},[]))
    with d.tx():review(d,t,Rules())
    assert not d.val("SELECT id FROM accounts WHERE role='champion'")
    d.close()
