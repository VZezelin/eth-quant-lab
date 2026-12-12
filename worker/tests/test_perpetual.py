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
