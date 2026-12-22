"""Synthetic data only. No market replay or external reservation."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(autouse=True)
def offline_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "research/external"))


def bars(n=360):
    times = np.arange(n) * 3600000
    s = pd.DataFrame(dict(t=times, o=100., h=100., l=100., c=100., v=20000., q=2e6, n=1))
    f = s.rename(columns=dict(t="open_time", o="open", h="high", l="low", c="close", v="volume"))
    return s, f.assign(fund=0., vol=0.)


def test_realized_costs_and_funding_with_two_identical_sizes():
    from q1_execution import matched
    _, f = bars(48)
    target = pd.Series(False, index=f.index)
    target.iloc[6:14] = target.iloc[22:30] = True
    f.loc[[16, 32], ["open", "close", "high", "low"]] = 102.
    f.loc[[8, 24], "fund"] = 100.  # flat before each entry
    f.loc[[16, 32], "fund"] = .1   # funding before exit
    v = matched(f, target)
    a, b = v["long"], v["short"]
    assert a["gross_usdt"] == -b["gross_usdt"] > 0
    assert a["funding_usdt"] == -b["funding_usdt"] < 0
    assert -a["funding_usdt"] == pytest.approx(a["gross_usdt"] / 20)
    for row in (a, b):
        assert row["closed"] == row["max_closes_30d"] == 2
        assert row["net_pct"] * 100 == pytest.approx(
            row["gross_usdt"] + row["funding_usdt"] - row["execution_cost_usdt"])
    f.loc[15, "volume"] = .001
    assert "rejected" in matched(f, target)


def test_end_of_period_cannot_manufacture_activity():
    from q1_execution import matched, max_closed, DAY
    _, f = bars(24)
    target = pd.Series(True, index=f.index)
    v = matched(f, target)["long"]
    assert v["truncated"] and v["closed"] == 0 and v["fees"] > 0
    assert max_closed([0, DAY*29, DAY*30], 30) == 2
    f.loc[4,"high"] = 200.
    assert matched(f, target)["rejected"] == "risk guard"


def test_daily_lags_and_no_peeking():
    from daily_lag_v1 import signal
    s, _ = bars()
    s.loc[6::24, "o"] = 102.
    flags = signal(s)
    assert flags[flags].index.tolist() == list(range(238, 360, 24))
    assert signal(s.iloc[:239]).iat[-1]
    s.loc[223:, "o"] = .1
    assert signal(s).iat[238]
    s.loc[4, "v"] = 0
    assert not signal(s).iat[238]


def test_oi_requires_complete_lookback_and_valid_labels():
    from oi_participation_v1 import align_oi, signal, HOURS
    records = pd.DataFrame(dict(create_time=HOURS[:100] + pd.Timedelta(minutes=50),
                                symbol="ETHUSDT", sum_open_interest=101.-np.arange(100)))
    s, f = bars(100)
    s.loc[99, "v"] *= 2
    assert signal(s, f, align_oi(records).iloc[:100]).iat[-1]
    duplicated = pd.concat([records,records.iloc[[97]]], ignore_index=True)
    assert not signal(s, f, align_oi(duplicated).iloc[:100]).iat[-1]


def test_complete_synthetic_screen_serializes_and_rejects():
    from q1_execution import screen
    s, f = bars()
    v = screen(s, f, "unit", s.index.to_series() % 12 == 0, 51714)
    json.dumps(v, allow_nan=False)
    assert set(v["screen"].values()) == {"reject"}
    for k in ("spot", "long", "short"):
        row = v["rules"]["unit"][k]
        assert row["max_closes_30d"] >= 20
        assert row["execution_cost_usdt"] == pytest.approx(sum(
            row[n] for n in ("fees", "half_spread_usdt", "slippage_usdt", "rounding_usdt")))
        assert "statistics" in v["failures"][k]


def test_position_breadth_requires_every_hour_and_both_directions():
    from position_breadth_v1 import signal
    rising = pd.Series(np.arange(20.) + 1)
    falling = 25 - rising
    assert signal(rising, falling).sum() == 14
    assert not signal(rising, rising).any()
    falling.iloc[7] = np.nan
    assert not signal(rising, falling).iloc[7:14].any()
    assert signal(rising, falling).iloc[14]


def test_settlement_uses_only_prior_rates_and_original_settlement_hour():
    from settlement_and_mark_v1 import settlement_event, HOUR
    t = pd.Series(np.arange(240) * HOUR)
    rates = pd.DataFrame(dict(calc_time=t.iloc[::8].to_numpy()+500,
                              last_funding_rate=.0001, funding_interval_hours=8))
    rates.loc[21,"last_funding_rate"] = .0002
    hits = settlement_event(t, rates)
    assert t[hits].tolist() == [21*8*HOUR]
    assert not settlement_event(t, rates.assign(last_funding_rate=0)).any()
    with pytest.raises(ValueError):
        settlement_event(t, rates.iloc[1:])


def test_mark_excursion_requires_mark_to_hold_prior_floor():
    from settlement_and_mark_v1 import mark_event
    s,f = bars(32)
    marks = f.copy()
    marks["low"] = 99.
    f.loc[[2,24,25,26],"low"] = 98
    marks.loc[25,"low"] = 98.5
    f.loc[26,"volume"] = 0
    assert mark_event(s,f,marks).loc[lambda x:x].index.tolist() == [24]


def test_coppock_first_upturn_while_still_below_zero():
    from coppock_and_vwap_v1 import coppock_turn
    spot, _ = bars(52)
    spot["c"] = 100 - np.minimum(np.arange(52), 30)
    hits = coppock_turn(spot)
    assert hits[hits].index.tolist() == [31]
    assert coppock_turn(spot.iloc[:32]).equals(hits.iloc[:32])


def test_vwap_discount_requires_closing_parity_and_volume():
    from coppock_and_vwap_v1 import vwap_convergence
    spot, prices = bars(5)
    prices["quote_volume"] = prices.volume * 99.8
    prices["low"] = 99.
    prices.loc[1, "close"] = 99.9
    prices.loc[2, "quote_volume"] = prices.volume.iloc[2] * 100
    spot.loc[3, ["v", "q"]] = 0.
    assert vwap_convergence(spot, prices).tolist() == [True, False, False, False, True]
    prices.loc[4, "quote_volume"] *= 2
    with pytest.raises(ValueError, match="price range"):
        vwap_convergence(spot, prices)


def test_direction_event_is_causal_and_needs_rearming():
    from direction_and_taker_v1 import direction_event
    spot, _ = bars(10)
    spot["c"] = [101., 100., 101., 104., 103., 105., 102., 104., 97., 100.]
    spot.loc[8, "v"] = 0.
    hits = direction_event(spot)
    assert list(np.flatnonzero(hits)) == [2, 7]
    assert hits.iloc[:6].equals(direction_event(spot.iloc[:6]))


def test_price_split_requires_both_markets_and_complete_windows():
    from direction_and_taker_v1 import taker_price_split
    spot, prices = bars(8)
    takers = pd.DataFrame(dict(t=spot.t, buy_base=10000., buy_quote=1001000.))
    prices = prices.assign(quote_volume=spot.q, taker_buy_volume=10000.,
                           taker_buy_quote_volume=999000.)
    assert not taker_price_split(spot, prices.assign(taker_buy_quote_volume=1000000.), takers).any()
    takers.loc[3, ["buy_base", "buy_quote"]] = 0.
    assert list(np.flatnonzero(taker_price_split(spot, prices, takers))) == [2, 6, 7]
    with pytest.raises(ValueError, match="timestamps"):
        taker_price_split(spot, prices, takers.iloc[1:])
    with pytest.raises(ValueError, match="volumes"):
        taker_price_split(spot, prices, takers.assign(buy_base=25000.))


def test_contract_pairs_do_not_repeat_spot_candidate():
    from q1_execution import screen
    spot, prices = bars()
    event = spot.index.to_series() % 12 == 0
    result = screen(spot, prices, "unit", event, 52388, contracts_only=True)
    assert set(result["screen"]) == {"long", "short"}
    assert set(result["benchmarks"]) == {"cash", "hold"}
    assert "spot" not in result["rules"]["unit"]


def test_nvi_closes_and_warmup():
    from negative_volume_index_v1 import signal
    s, _ = bars(300)
    s.loc[255:, "c"] = 102.
    assert not signal(s).any()
    s.loc[255, "v"] = 19000.
    assert signal(s)[lambda flags: flags].index.tolist() == [255]
    assert signal(s.iloc[:256]).iat[-1]
    with pytest.raises(ValueError):
        signal(s.drop(index=100))


def test_gravity_and_reversal_gap_on_completed_bars():
    from turning_points_20261222 import gravity_turn, reversal_gap
    s, f = bars(15)
    s.loc[12, ["h", "l"]] = 102.
    assert gravity_turn(s, f).loc[lambda flag: flag].index.tolist() == [12]
    s["c"] = [100, 101, 100, 101, 100, 101, 100, 101, 102] + [102]*6
    f["close"] = np.arange(15) + 100.
    assert reversal_gap(s, f).loc[lambda flag: flag].index.tolist() == [8]
    s.loc[4, "c"] = 101.
    assert not reversal_gap(s, f).iat[8]
