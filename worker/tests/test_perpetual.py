import numpy as np
import pandas as pd
import requests
from ethlab.db import Store
from ethlab import perpetual
from ethlab.perpetual import HOUR, signals, replay

def test_signals_are_invariant_to_future_bars():
    rng=np.random.default_rng(42)
    prices=2000*np.exp(rng.normal(0,.012,900).cumsum())
    df=pd.DataFrame(dict(o=prices,h=prices*1.01,l=prices*.99,c=prices,fund=0),index=np.arange(900)*HOUR)
    for short_sample,full in zip(signals(df.iloc[:603]),signals(df)):
        assert np.array_equal(short_sample,full[:603])
    zero=df.assign(o=2000.,c=2000.,h=2000.,l=2000.)
    assert all(v["net"]==0 for v in replay(zero,200*HOUR,899*HOUR).values())


def test_unavailable_feed_does_not_create_trades_or_stop_archives(monkeypatch):
    db = Store("sqlite:///:memory:")
    db.set(perpetual.KEY + "/result", {"qualified": []})
    checks, observations = [], []
    def unavailable(db, t):
        observations.append(t)
        response = requests.Response()
        response.status_code = 451
        raise requests.HTTPError(response=response)
    monkeypatch.setattr(perpetual, "observe", unavailable)
    monkeypatch.setattr(perpetual, "prospective_month", lambda db, t: checks.append(t))
    for t in (0, HOUR, 24*HOUR):
        perpetual.cycle(db, t)
    assert checks == [0, HOUR, 24*HOUR]
    assert observations == [0, 24*HOUR]
    assert db.get(perpetual.KEY + "/accounts") is None
    db.close()


def test_next_sample_follows_actual_response_and_survives_restart(monkeypatch):
    db = Store("sqlite:///:memory:")
    calls = []
    def slow_read(db, t):
        calls.append(t)
        db.set(perpetual.FEED + "/status", dict(state="observed", at=t+1850))
    monkeypatch.setattr(perpetual, "observe", slow_read)
    start = HOUR
    due = perpetual.cycle(db, start)
    assert due == start + 1850 + perpetual.SAMPLE_INTERVAL
    assert perpetual.cycle(db, start + perpetual.SAMPLE_INTERVAL) == due
    assert perpetual.cycle(db, due) == due + 1850 + perpetual.SAMPLE_INTERVAL
    assert calls == [start, due]
    db.close()


def test_sample_is_fresh_idempotent_and_separate_from_shadow_accounts(monkeypatch):
    import json
    db = Store("sqlite:///:memory:")
    t = 20 * HOUR + 30000
    sample = dict(symbol="ETHUSDT", t=t-100, sampled=t-20, markTime=t-1000,
                  bid=1999, ask=2000, bidQty=1, askQty=1, mark=2000, index=2000,
                  bar=dict(t=19*HOUR, open=2000, high=2020, low=1990, close=2010, volume=100),
                  funding=[dict(t=16*HOUR, rate=-.0001, mark=1998)])
    calls = []
    def public_post(url, **kwargs):
        assert url == perpetual.COLLECTOR and not kwargs["allow_redirects"]
        calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(sample).encode()
        return response
    monkeypatch.setenv("LAB_SNAPSHOT_TOKEN", "x"*32)
    monkeypatch.setattr(perpetual.requests, "post", public_post)
    monkeypatch.setattr(perpetual, "now_ms", lambda: t)
    for when in (t, t+10):
        perpetual.sample_market(db, when)
    assert len(calls) == 1
    assert db.get(perpetual.FEED + "/latest") == sample
    assert db.get(perpetual.KEY + "/accounts") is None
    old = sample.copy()
    sample["t"] = t-30000
    perpetual.sample_market(db, t+perpetual.SAMPLE_INTERVAL)
    assert db.get(perpetual.FEED + "/latest") == old
    assert db.get(perpetual.FEED + "/status")["state"] == "unavailable"
    db.close()


def test_monthly_replay_caps_exposure_delays_entries_and_rejects_risk(monkeypatch):
    import pytest
    times = np.arange(40)*HOUR
    df = pd.DataFrame(dict(o=100., c=100., h=100., l=100., v=10000., fund=0.), index=times)
    target = np.zeros(40)
    target[25:33] = 1
    monkeypatch.setattr(perpetual, "signals", lambda _: (target, -target))
    df.loc[26*HOUR, "fund"] = 20
    df.loc[28*HOUR, "fund"] = .1
    rows = replay(df, 24*HOUR, 40*HOUR)
    assert rows["long"]["closed"] == rows["short"]["closed"] == 1
    assert 0 < rows["short"]["funding_usdt"] <= 1
    assert rows["long"]["funding_usdt"] == pytest.approx(-rows["short"]["funding_usdt"])
    df.loc[29*HOUR, "l"] = 40
    rejected = replay(df, 24*HOUR, 40*HOUR)["long"]
    assert rejected["risk_breach"] and rejected["net"] is None


def test_rollover_waits_out_rpc_and_does_not_relax_freshness():
    import pytest
    end = 125 * HOUR
    safe = perpetual.safe_sample_time
    assert safe(end-35000) == end-35000
    for t in (end-20000, end-5600, end-100, end, end+8000):
        assert safe(t) == end+15000
    assert safe(end+15000) == end+15000
    t = end+100
    book = dict(symbol="ETHUSDT", t=t, sampled=t, markTime=t, bid=99, ask=100, bidQty=1,
                askQty=1, mark=100, index=100,
                bar=dict(t=end-HOUR, open=100, high=100, low=100, close=100, volume=10),
                funding=[dict(t=120*HOUR, mark=100, rate=0.)])
    perpetual.validate_sample(book, t, 12)
    for field in ("t","markTime","sampled"):
        with pytest.raises(perpetual.InvalidSample, match="Invalid closed futures bar"):
            perpetual.validate_sample(dict(book, **{field: end-1}), t, 12)
