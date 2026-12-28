from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest

from ethlab.config import DAY, Rules
from ethlab.db import Store
from ethlab.execution import rolling_closes, simulate
from ethlab.research import (HOUR, SELECTION, record, register, reserve_external,
                             training_history, training_profile)
from ethlab.strategy import Spec, candidates, rule_key
from ethlab.views import validation_audit


def test_window_uses_completed_sales_and_excludes_left_endpoint():
    closes = [{"t": t, "pnl": 0} for t in (0, DAY, 30*DAY)]
    assert rolling_closes([]) == 0
    assert rolling_closes(closes + [{"t": 31*DAY, "pnl": None}]) == 2


def test_cost_breakdown_matches_equity_on_flat_market():
    bars = pd.DataFrame(dict(t=np.arange(12)*HOUR, o=100., h=101., l=99., c=100., v=50000.))
    signal = [1.]*5 + [0.]*7
    m, _, fills = simulate(bars, signal, Spec("ema"), Rules())
    assert len(fills) == 2 and m["max_closes_30d"] == 1
    assert -m["pnl"] == pytest.approx(m["execution_cost_usdt"])
    assert -m["pnl"] == pytest.approx(sum(m[key] for key in (
        "fees", "half_spread_usdt", "slippage_usdt", "rounding_usdt")))
    maker, _, _ = simulate(bars, signal, Spec("grid", order="limit"), Rules())
    assert maker["execution_cost_usdt"] == maker["fees"] > 0


def test_parent_selection_uses_only_comparable_training_and_realized_frequency():
    rules = Rules()
    base = dict(net_return=.05, max_closes_30d=20, drawdown=.04)
    stressed = dict(daily_returns=[.001]*90, drawdown=.02)
    good = training_profile(base, stressed, rules)
    assert good["parent_eligible"]
    weak = training_profile(base, dict(stressed, daily_returns=[.002]*60 + [-.001]*30), rules)
    assert weak["score"] < good["score"] and not weak["parent_eligible"]
    assert not training_profile(dict(base, max_closes_30d=19), stressed, rules)["parent_eligible"]
    assert not training_profile(base, dict(stressed, drawdown=.14), rules)["parent_eligible"]
    db = Store("sqlite:///:memory:")
    valid, failed, old = Spec("ema"), Spec("rsi"), Spec("adx")
    for spec, profile in [(valid, good), (failed, weak), (old, None)]:
        register(db, spec, "test", None, 0)
        record(db, spec, "training", 0, 90*DAY, {"score": 5, "training_profile": profile}, 0)
        record(db, spec, "validation", 90*DAY, 180*DAY, {"training_profile": good}, 1)
    recent, allowed = training_history(db, 0, 90*DAY, rules)
    assert allowed == {valid.id}
    assert training_history(db, 0, 91*DAY, rules) == ([], set())
    assert training_history(db, 0, 90*DAY, replace(rules, taker_bps=20))[1] == set()
    pool = list(candidates(14, recent, pd.DataFrame(), 8, parent_ids=allowed))
    assert {p for _, _, p in pool if p} == allowed
    assert all(p is None for _, _, p in candidates(14, recent, pd.DataFrame(), 8, parent_ids=set()))
    db.close()


def test_same_volume_predicate_only_costs_one_trial():
    assert rule_key(Spec("volume", level=.8, gate="volume")) == rule_key(Spec("volume", level=.9))
    assert rule_key(Spec("volume", level=.8, gate="liquid")) == rule_key(Spec("volume", level=.8))
    assert rule_key(Spec("volume", level=.8, gate="trend")) != rule_key(Spec("volume", level=.8))


def test_new_activity_check_does_not_reclassify_old_records():
    db = Store("sqlite:///:memory:")
    fold = dict(net_return=.01, drawdown=.02, closes=19, max_closes_30d=19)
    result = dict(folds=[fold]*3, stress_return=.001, adjusted_p=.01,
                  rules=Rules().json(), neighbor_returns=[.01, .01],
                  monte_carlo=dict(drawdown95=.08, lower_return=.01))
    old = dict(ts=0, result=result)
    fresh = dict(ts=0, result=dict(result, search_protocol=SELECTION))
    assert validation_audit(db, 0, [old, fresh], 96)["failed_checks"] == {"paper_activity": 1}
    db.close()


def test_future_reservations_share_quota_and_survive_repeat():
    db = Store("sqlite:///:memory:")
    day = (date(2026, 12, 19) - date(1970, 1, 1)).days
    db.set("outside_trials", 96)
    assert reserve_external(db, day-1, 96) == 15
    assert reserve_external(db, day, 96) == 6
    assert reserve_external(db, day+1, 5) == 3
    assert reserve_external(db, day+1, 6) == 6
    assert reserve_external(db, day+1, 96) == 6
    assert db.get("outside_trials") == 123
    assert reserve_external(db, day+2, 2) == 0
    assert reserve_external(db, day+2, 3) == 3
    assert reserve_external(db, day+2, 96) == 3
    assert db.get("outside_trials") == 126
    assert reserve_external(db, day+3, 2) == 0
    assert reserve_external(db, day+3, 3) == 3
    assert reserve_external(db, day+3, 96) == 3
    assert db.get("outside_trials") == 129
    assert reserve_external(db, day+4, 3) == 0
    assert reserve_external(db, day+4, 4) == 4
    assert reserve_external(db, day+4, 96) == 4
    assert db.get("outside_trials") == 133
    db.close()


def test_turnover_targets_are_causal_and_expire_after_six_hours():
    from ethlab.research import TURNOVER_STUDIES, causal, perturb
    from ethlab.strategy import turnover_event
    for spec in TURNOVER_STUDIES:
        prices = np.full(40, 100.)
        quote = np.full(40, 1000.)
        if spec.family == "impact_release":
            prices[:26] = 100 * np.cumprod([1] + [1.02, .995]*12 + [1.01])
            prices[26:] = prices[25]
        else:
            prices[2:25] = 90
            prices[25:] = 94
            quote[25] = 20000
        x = pd.DataFrame(dict(t=np.arange(40)*HOUR, c=prices, q=quote))
        assert turnover_event(x, spec.family).iat[25]
        out = causal(x, spec)
        assert out.iat[30] == 1 and out.iat[31] == 0
        assert out.iloc[:26].equals(causal(x.iloc[:26], spec))
        assert causal(x.drop(17), spec).loc[25] == 0
        x.loc[17, "q"] = 0
        assert not turnover_event(x, spec.family).iat[25]
        assert len({rule_key(perturb(spec, f, x)) for f in (.85, 1., 1.15)}) == 3
        assert rule_key(replace(spec, level=2, slow=72)) == rule_key(spec)


def test_training_preference_penalizes_idle_rules_without_changing_eligibility():
    db = Store("sqlite:///:memory:")
    rules = Rules()
    for spec, closes in ((Spec("ema"), 0), (Spec("rsi"), 20)):
        register(db, spec, "test", None, 0)
        profile = dict(protocol=SELECTION, rules=rules.json(), score=0., parent_eligible=False)
        record(db, spec, "training", 0, DAY, dict(max_closes_30d=closes, training_profile=profile), 1)
    scores, parents = training_history(db, 0, DAY, rules)
    by_family = {spec.family: score for spec, score in scores}
    assert by_family["rsi"] > by_family["ema"]
    assert not parents
    db.close()


def test_regime_return_uses_only_previously_executable_moves():
    from ethlab.research import REGIME_RETURN, causal, perturb
    # The first 24-hour feature, eight-hour maturity and 120 full observations.
    n = 270
    i = np.arange(n)
    x = pd.DataFrame(dict(t=i*HOUR, c=2000.+i, o=2000.*1.002**i, v=1000.))
    spec = REGIME_RETURN
    y = causal(x,spec)
    assert np.flatnonzero(y)[0] == 24+8+119
    assert y.iloc[:175].equals(causal(x.iloc[:175],spec))
    assert not causal(x.assign(o=2000.),spec).any()
    assert not causal(x.assign(o=2000.*1.0005**i),spec).any()
    assert not causal(x.drop(143),spec).any()
    assert not causal(x.assign(v=x.v.mask(i==149,0)),spec).any()
    assert {perturb(spec, f, x).fast for f in (.85,1.,1.15)} == {5,6,7}


def test_regime_return_matches_an_explicit_hourly_loop():
    from ethlab.research import REGIME_RETURN, causal
    rng = np.random.default_rng(20261228)
    n = 500
    price = 1000 * np.exp(np.cumsum(rng.normal(.0009,.01,n)))
    volume = rng.uniform(100,500,n)
    x = pd.DataFrame(dict(t=np.arange(n)*HOUR, c=price, o=np.roll(price,1), v=volume))
    tags = {i: (price[i]>price[i-6],volume[i]>np.median(volume[i-24:i])) for i in range(24,n)}
    expected = np.zeros(n)
    for i in range(151,n):
        moves = [x.o.iat[j+8]/x.o.iat[j+2]-1 for j in range(i-127,i-7) if tags[j]==tags[i]]
        if len(moves)>=24 and np.mean(moves)>.005:
            expected[i:i+6] = 1
    assert 0 < expected.sum() < n-151
    assert np.array_equal(causal(x,REGIME_RETURN),expected)
