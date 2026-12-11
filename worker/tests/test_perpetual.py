import numpy as np
import pandas as pd
from ethlab.perpetual import HOUR, signals, replay

def test_signals_are_invariant_to_future_bars():
    rng=np.random.default_rng(42)
    prices=2000*np.exp(rng.normal(0,.012,900).cumsum())
    df=pd.DataFrame(dict(o=prices,h=prices*1.01,l=prices*.99,c=prices,fund=0),index=np.arange(900)*HOUR)
    for short_sample,full in zip(signals(df.iloc[:603]),signals(df)):
        assert np.array_equal(short_sample,full[:603])
    zero=df.assign(o=2000.,c=2000.,h=2000.,l=2000.)
    assert all(v["net"]==0 for v in replay(zero,200*HOUR,899*HOUR).values())
