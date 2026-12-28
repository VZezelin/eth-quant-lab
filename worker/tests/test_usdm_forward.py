"""No external services or historical returns. The order books below are synthetic."""
from datetime import date
import json
from dataclasses import replace

import pytest
import requests

from ethlab import perpetual, usdm_forward as pair
from ethlab.db import Store
from ethlab.config import DAY, Rules, SEED_CASH
from ethlab.perpetual import HOUR, SAMPLE_INTERVAL as STEP, FEED
from ethlab.research import reserve_external
from ethlab.views import snapshot


T = 31 * HOUR + 30_000
R = Rules()


def sample(t, bid=1999.99, ask=2000., volume=5000., move=.01, depth=100, rate=.0001):
    hour = t // HOUR
    return dict(symbol="ETHUSDT", t=t, markTime=t-200, sampled=t+100,
                bid=bid, ask=ask, bidQty=depth, askQty=depth, mark=ask, index=ask,
                bar=dict(t=(hour-1)*HOUR, open=2000., high=2050., low=1950.,
                         close=2000.*(1+move), volume=volume),
                funding=[dict(t=t//pair.SETTLEMENT*pair.SETTLEMENT, mark=2100., rate=rate)])


def seed(db):
    for h in range(7,31):
        db.set(FEED+"/hour/"+str(h), sample(h*HOUR+30_000, move=0., volume=1000.))
    db.set("external_reservations", {pair.STUDY: dict(slots=2, day=1)})
    pair.process(db, sample(T-STEP), T-STEP+200, R)


@pytest.fixture
def db():
    db = Store("sqlite:///:memory:")
    seed(db)
    yield db
    db.close()


def tick(db, t, rules=R, **kwargs):
    book = sample(t, **kwargs)
    perpetual.validate_sample(book, t+200, rules.max_age_s)
    pair.process(db, book, t+200, rules)
    return db.get(pair.KEY)


def test_shared_budget_once_only_and_no_unreserved_execution():
    db = Store("sqlite:///:memory:")
    day = (date(2026,12,28) - date(1970,1,1)).days
    db.set("outside_trials",96)
    assert reserve_external(db,day-1,96) == 46
    assert db.get("outside_trials") == 142
    assert reserve_external(db,day,1) == 0
    assert tick(db, day*DAY + T) is None
    for _ in range(2):
        assert reserve_external(db,day,2) == 2
        assert db.get("outside_trials") == 144
    assert not tick(db, day*DAY+T)["signals"]
    db.close()


def test_impulse_requires_contiguous_candles_volume_volatility_and_new_close(db):
    bar = sample(T)["bar"]
    assert pair.impulse(db, bar, R) == (True,25)
    assert not pair.impulse(db, dict(bar, volume=1000), R)[0]
    assert not pair.impulse(db, dict(bar, close=2010), R)[0]
    assert not pair.impulse(db, bar, replace(R, vol_ceiling=.001))[0]
    db.sql("DELETE FROM kv WHERE k=?", (FEED+"/hour/11",))
    assert not tick(db,T)["pending"]
    db.set(FEED+"/hour/11", sample(11*HOUR+30_000, move=0., volume=1000.))
    assert not tick(db,T+STEP)["pending"]  # no retroactive decision


def test_pair_only_fills_on_later_book_and_reconciles_cash_with_both_funding_signs(db):
    state = tick(db, T)
    assert state["signals"] == 1 and state["qty"] == 0.
    assert tick(db,T+400)["qty"] == 0.
    opened = tick(db,T+STEP)
    qty = opened["qty"]
    assert 0 < qty <= .5 and qty*1000 == round(qty*1000)
    assert opened == tick(db,T+STEP)
    assert opened["recent"][0]["long"]["price"] > 2000
    assert opened["recent"][0]["short"]["price"] < 1999.99
    # No payment on entry for a settlement that was already in the past.
    assert opened["accounts"]["long"]["funding"] == 0.
    for i in range(2,73):
        assert tick(db,T+i*STEP)["qty"] == qty
    waiting = tick(db,T+73*STEP, depth=.001)
    assert waiting["status"] == "exit pending" and waiting["closes"] == 0
    final = tick(db,T+74*STEP, bid=2019.99, ask=2020.)
    assert final["closes"] == 1 and final["qty"] == 0
    entry, exit_fill = final["recent"]
    for side, sign in pair.SIDES.items():
        a = final["accounts"][side]
        assert a["funding"] == pytest.approx(-sign * qty * .0001 * 2100)
        gross = sign * qty * (exit_fill[side]["price"] - entry[side]["price"])
        assert a["equity"] == pytest.approx(SEED_CASH + gross + a["funding"] - a["fees"])
        assert a["stress"] < a["net"]
    assert not final["qualifying"]
    assert db.val("SELECT count(*) FROM kv WHERE k LIKE ?", (pair.STUDY+"/fill/%",)) == 2
    for table in ("fills","accounts","experiments","signals"):
        assert db.val("SELECT count(*) FROM "+table) == 0


def test_missing_settlement_blocks_marks_and_exits_then_recovers(db):
    tick(db,T)
    entry = tick(db,T+STEP)
    t = 32*HOUR+30_000
    bad = sample(t)
    bad["funding"][0]["t"] -= 8 * HOUR
    pair.process(db, bad, t+200, R)
    view = snapshot(db,t+200)["usdm_pair"]
    assert view["status"] == "funding incomplete" and "accounts" not in view
    assert db.get(pair.KEY)["last_t"] == entry["last_t"]
    state = tick(db, t+STEP, rate=-.0002)
    assert state["accounts"]["long"]["funding"] == pytest.approx(entry["qty"]*.0002*2100.)
    assert state["accounts"]["short"]["funding"] < 0
    assert state["gaps"] == 1
    assert tick(db,t+2*STEP)["closes"] == 1
    assert pair.transfers(sample(56*HOUR+30_000),T) is None


@pytest.mark.parametrize("mode",["restart","pause","gap","depth"])
def test_pending_signal_is_not_a_guaranteed_fill(db,mode):
    tick(db,T)
    if mode == "restart":
        db.set("leader_since",T+500)
    if mode == "pause":
        db.set("kill",True)
    s = tick(db,T+(3 if mode=="gap" else 1)*STEP, depth=.01 if mode=="depth" else 100)
    assert not s["pending"] and not s["qty"] and not s["recent"]


def test_pause_keeps_liability_and_stop_uses_later_real_book(db):
    tick(db,T)
    opened = tick(db,T+STEP)
    stopped = tick(db,T+2*STEP,bid=1600.,ask=1600.01)
    assert stopped["halt"] == "long risk limit" and stopped["qty"] == opened["qty"]
    db.set("kill",True)
    assert tick(db,T+3*STEP)["qty"] == opened["qty"]
    db.set("kill",False)
    closed = tick(db,T+4*STEP)
    assert not closed["qty"] and closed["status"] == "stopped"
    assert len(tick(db,T+HOUR)["recent"]) == 2


def test_capped_size_and_no_replay_after_registration(db):
    cap = replace(R, max_position=.02)
    qty = pair.entry_size(pair.initial(T),sample(T),cap)
    assert qty*pair.price(sample(T),1,cap,True)*(1+1.5*pair.fee(cap)) <= 200
    assert pair.entry_size(pair.initial(T),sample(T,depth=2),R) == .024
    db.set(pair.KEY,pair.initial(T))
    assert tick(db,T)["signals"] == 0


def test_observe_through_dashboard_and_failure_boundary(db,monkeypatch):
    monkeypatch.setenv("LAB_SNAPSHOT_TOKEN","test-only"*5)
    def post(t):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(sample(t)).encode()
        monkeypatch.setattr(perpetual.requests,"post",lambda *a,**k: response)
        monkeypatch.setattr(perpetual,"now_ms",lambda: t+200)
        perpetual.sample_market(db,t)
    post(T)
    post(T+STEP+500)
    state = snapshot(db,T+STEP+800)
    assert state["usdm_pair"]["qty"] > 0
    assert state["perp_observation"]["state"] == "observed"
    assert not state["counts"]["working_fills"]
    assert "accounts" not in snapshot(db,T+4*STEP)["usdm_pair"]
    def fail(*args):
        raise ValueError("injected failure")
    monkeypatch.setattr(pair,"process",fail)
    post(T+2*STEP+1000)
    failed = snapshot(db,T+2*STEP+1500)
    assert failed["perp_observation"]["state"] == "observed"
    assert "accounts" not in failed["usdm_pair"]
