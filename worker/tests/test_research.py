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

def test_bootstrap_resolves_large_search_without_softening_the_threshold():
    from ethlab.research import bootstrap
    daily = np.linspace(.001, .003, 120)
    family = 120
    strong = bootstrap(daily, 42, multiplicity=family)
    assert strong["p_status"] == "complete"
    assert strong["draws"] == strong["planned_draws"] == 12000
    assert strong["p"] == 1 / 12001 and family * strong["p"] < .05
    initial = bootstrap(daily, 42)
    assert initial["lower_return"] == strong["lower_return"]
    assert initial["drawdown95"] == strong["drawdown95"]
    weak = bootstrap(-daily, 42, multiplicity=family)
    assert weak["p_status"] == "rejection_certain" and weak["draws"] < weak["planned_draws"]
    assert .05 <= family * weak["p_lower"] <= family * weak["p"]
    unfinished = bootstrap(daily, 42, multiplicity=family, cpu_deadline=0)
    assert unfinished["p_status"] == "cpu_budget" and family * unfinished["p"] >= .05

def test_bootstrap_block_sums_match_full_resampled_paths():
    from ethlab.research import bootstrap
    daily = np.random.default_rng(91).normal(.0003, .01, 97)
    n = 1024
    block = 5
    starts = np.random.default_rng(32).integers(len(daily), size=(n, 20))
    paths = daily[((starts[:, :, None] + np.arange(block)) % len(daily)).reshape(n, -1)[:, :len(daily)]]
    vanilla_p = (1 + ((paths - daily.mean()).mean(axis=1) >= daily.mean()).sum()) / (n + 1)
    result = bootstrap(daily, 32)
    assert result["p"] == result["p_lower"] == vanilla_p
    assert result["risk_draws"] == n

def test_trial_family_is_fixed_across_restarts_and_counts_previous_trials():
    from ethlab.research import trial_family_size
    d = Store("sqlite:///:memory:")
    for ident in ("older/v/validation", "g2/item/validation"):
        d.sql("INSERT INTO experiments VALUES (?,?, 'validation',0,0,1,'{}')", (ident, "v"))
    assert trial_family_size(d, "g2", 6) == 7
    d.sql("INSERT INTO experiments VALUES ('another/v/validation','v','validation',0,0,1,'{}')")
    assert trial_family_size(d, "g2", 6) == 7
    assert trial_family_size(d, "g3", 2) == 5
    d.close()

def test_live_storage_retention_preserves_fills_and_hourly_features():
    from ethlab.batch import observed_books
    from ethlab.worker import expire_observations
    d = Store("sqlite:///:memory:")
    now = START + DAY
    r = Rules.load({"tape_retention_minutes": 5, "book_retention_minutes": 10})
    for i, age in enumerate([11, 7, 5, 1]):
        t = now - age * MINUTE
        d.sql("INSERT INTO tape VALUES (?,?,100,1,0)", (i, t))
        d.sql("INSERT INTO books VALUES (?,?,99,101,1,1,'[]')", (t, i))
    d.sql("INSERT INTO book_features VALUES (?,3,0.2)", (START,))
    d.sql("INSERT INTO fills VALUES ('v',?,1,'buy',100,1,0.1,NULL,'test')", (START,))
    expire_observations(d, now, r)
    assert d.val("SELECT count(*) FROM tape") == 2
    assert d.val("SELECT count(*) FROM books") == 3
    assert observed_books(d, now - 7 * MINUTE, now)["observed_book_span_s"] == 360
    assert observed_books(d, now, now + MINUTE)["observed_book_span_s"] is None
    expire_observations(d, now + MINUTE, r)
    assert d.val("SELECT count(*) FROM tape") == 2
    expire_observations(d, now + 5 * MINUTE, r)
    assert d.val("SELECT count(*) FROM tape") == 0
    assert d.val("SELECT count(*) FROM fills") == d.val("SELECT count(*) FROM book_features") == 1
    d.close()


def test_search_schedule_preserves_operator_settings_and_daily_quota(monkeypatch):
    from ethlab.research import evaluate
    today = START + 4 * 365 * DAY
    d = Store("sqlite:///:memory:")
    setup(d, today)
    assert d.get("rules")["trials_per_day"] == 96
    d.set("rules", {"trials_per_day": 8})
    setup(d, today)
    assert d.get("rules")["trials_per_day"] == 8
    d.sql("INSERT INTO experiments VALUES (?,?,?,?,?,?,?)",
          ("legacy", BASE[2].id, "validation", today, 0, 1, "{}"))
    reads = []
    def empty_history(*args):
        reads.append(1)
        return pd.DataFrame()
    monkeypatch.setattr("ethlab.research.history", empty_history)
    rules = Rules.load(d.get("rules"))
    evaluate(d, today, rules)
    assert reads == []
    evaluate(d, today + 3 * HOUR, rules)
    assert reads == [1]
    d.set("completed_generation", f"g{today // DAY}s1")
    evaluate(d, today + 3 * HOUR, rules)
    assert reads == [1]
    d.close()


def test_candidate_batch_explores_underrepresented_families():
    from ethlab.strategy import Spec, candidates
    previous = [(Spec("ema"), 1.0)] * 12
    results = list(candidates(42, previous, pd.DataFrame(), 4))
    spec, method, parent = results[-1]
    assert len(results) == 4 and method == "family_exploration"
    assert spec.family not in ("ema", "ml", "imbalance") and parent is None
    assert results == list(candidates(42, previous, pd.DataFrame(), 4))


def test_hourly_quota_counts_existing_trials(monkeypatch):
    from ethlab.research import evaluate
    day = START + 4 * 365 * DAY
    db = Store("sqlite:///:memory:")
    setup(db, day)
    rules = Rules.load(db.get("rules"))
    for i in range(4):
        db.sql("INSERT INTO experiments VALUES (?,?,?,?,?,?,?)",
               (str(i), BASE[2].id, "validation", day, 0, 1, "{}"))
    reads = []
    def empty_history(*args):
        reads.append(1)
        return pd.DataFrame()
    monkeypatch.setattr("ethlab.research.history", empty_history)
    evaluate(db, day, rules)
    assert not reads
    evaluate(db, day + HOUR, rules)
    assert reads == [1]
    db.close()


def test_bulk_screen_uses_distinct_parameters_and_charges_next_open_turnover():
    from ethlab.screen import screen
    rules = Rules()
    prices = 100 * np.exp(np.arange(600) * .01)
    bars = pd.DataFrame({"t": START + np.arange(600)*HOUR, "o": prices, "c": prices})
    selected, summary = screen(bars, 12, rules, 4)
    assert summary["variants"] == 2048
    assert len({spec.id for spec in selected}) == 4
    assert summary["best_training_score"] > 0
    # A flat execution price eliminates returns even with bullish close signals.
    rejected, flat = screen(bars.assign(o=100.), 12, rules, 4)
    assert flat["best_training_score"] < 0
    assert rejected == []
    assert selected == screen(bars, 12, rules, 4)[0]


def test_bulk_respects_last_daily_slot_and_counts_screened_trials(monkeypatch):
    from ethlab.research import SLOW_STUDIES, evaluate
    day = START + 4 * 365 * DAY
    db = Store("sqlite:///:memory:")
    setup(db, day)
    rules = Rules(trials_per_day=1)
    times = np.arange(START, day, HOUR)
    bars = pd.DataFrame(dict(t=times, o=100., h=101., l=99., c=100., v=100., q=10000., imb=np.nan))
    monkeypatch.setattr("ethlab.research.history", lambda *args: bars)
    db.set("combination_pilot_v1", True)
    db.set("screen/bulk-previous", {"variants": 2048})
    evaluate(db, day, rules, bulk=True)
    evaluate(db, day + HOUR, rules, bulk=True)
    rows = db.rows("SELECT version, result FROM experiments WHERE stage='validation'")
    assert len(rows) == 1 and rows[0]["version"] == SLOW_STUDIES[0].id
    assert json.loads(rows[0]["result"])["multiplicity"] == 4096 + 96 + 20 + 3
    db.close()


def test_study_signals_use_closed_bars_and_expire():
    from ethlab.research import STUDIES, causal
    times = START + np.arange(225) * HOUR
    bars = pd.DataFrame(dict(t=times, h=101., l=99., c=100., v=100.))
    bars.loc[167, ["h", "c"]] = [111., 110.]
    bars.loc[195, ["l", "h", "c", "v"]] = [90., 100., 99., 250.]
    for spec, trigger in zip(STUDIES, (167, 195)):
        signal = causal(bars, spec)
        assert list(np.flatnonzero(signal)) == list(range(trigger, trigger + spec.fast))
        assert causal(bars.iloc[:trigger+1], spec).iloc[-1] == 1


def test_registered_combinations_cannot_use_future_prices_or_cross_gaps():
    from ethlab.research import STUDIES, causal
    rng = np.random.default_rng(15)
    prices = 2000 * np.exp(rng.normal(0, .008, 3000).cumsum())
    bars = pd.DataFrame(dict(t=START+np.arange(len(prices))*HOUR, c=prices,
                             h=prices*1.002, l=prices*.998, v=rng.lognormal(size=len(prices))))
    for spec in STUDIES[2:8]:
        series = causal(bars, spec)
        assert series.isin([0., 1.]).all() and series.sum() > 0
        pd.testing.assert_series_equal(series.iloc[:1300], causal(bars.iloc[:1300], spec))
        broken = bars.drop(1500)
        pd.testing.assert_series_equal(causal(broken, spec).loc[1501:], causal(bars.loc[1501:], spec))


def test_flow_horizon_prefix_and_trade_count():
    from ethlab.research import FLOW_STUDIES, causal
    from ethlab.flow import DEVELOPMENT
    assert set(DEVELOPMENT) == {s.id for s in FLOW_STUDIES}
    rng = np.random.default_rng(2121)
    prices = 2000 * np.exp(rng.normal(0, .009, 800).cumsum())
    bars = pd.DataFrame(dict(t=START+np.arange(len(prices))*HOUR, c=prices, o=prices,
                             h=prices*1.002, l=prices*.998, v=10., q=10*prices, n=100))
    for spec in FLOW_STUDIES:
        signal = causal(bars, spec)
        assert signal.isin([0., 1.]).all()
        pd.testing.assert_series_equal(signal.iloc[:403], causal(bars.iloc[:403], spec))
    bars = bars.assign(o=100., h=101., l=99., c=100., v=10., q=1000.)
    bars.loc[180, ["c", "h", "n", "q"]] = [103., 104., 40, 1020.]
    assert list(np.flatnonzero(causal(bars, FLOW_STUDIES[0]))) == list(range(180, 216))
    assert causal(bars.drop(181), FLOW_STUDIES[0]).loc[182:].sum() == 0
    assert not causal(bars.assign(n=0), FLOW_STUDIES[0]).any()


def test_identical_unproductive_training_stops_without_erasing_trials():
    from ethlab.screen import bounded_screen
    from ethlab.research import trial_family_size
    db=Store("sqlite:///:memory:")
    train=pd.DataFrame(dict(t=START+np.arange(600)*HOUR,o=100.,c=100.))
    rules=Rules()
    for k in range(4):
        best, details=bounded_screen(db,train,k,rules,4)
        assert not best
        assert details["variants"]==(2048 if k<2 else 0)
        db.set("screen/bulk-"+str(k),details)
    assert trial_family_size(db,"next",8)==4104
    assert bounded_screen(db,train,10,Rules(taker_bps=15),4)[1]["variants"]==2048
    train.loc[50,"o"]=101.
    assert bounded_screen(db,train,10,rules,4)[1]["variants"]==2048
    db.close()

def test_duplicate_draws_ignore_unused_parameters_and_preserve_filter_inputs():
    from dataclasses import replace
    from ethlab.research import distinct_trials, register
    from ethlab.strategy import Spec, rule_key

    db = Store("sqlite:///:memory:")
    setup(db, START)
    setup(db, START)
    assert db.get("outside_trials") == 96
    ema = Spec("ema", 6, 48)
    register(db, ema, "test", None, START)
    db.sql("INSERT INTO experiments VALUES (?,?, 'validation',0,0,1,'{}')", ("old", ema.id))
    rsi = Spec("rsi", 8, 48)
    gated = replace(rsi, gate="volume")
    changed = replace(gated, slow=96)
    proposals = [replace(ema, level=2.), rsi, replace(rsi, slow=64), gated, changed]
    selected = distinct_trials(db, ((s.payload(), "test", None) for s in proposals), 3)
    assert [Spec(**s) for s, _, _ in selected] == [rsi, gated, changed]
    assert rule_key(replace(ema, order="limit")) != rule_key(ema)
    assert rule_key(Spec("momentum", 8, gate="quiet")) != rule_key(Spec("momentum", 16, gate="quiet"))
    db.close()


def test_external_trio_waits_for_capacity_and_counts_once_after_restart(tmp_path):
    from ethlab.research import reserve_external, trial_family_size
    from datetime import date

    day = (date(2026, 12, 14) - date(1970, 1, 1)).days
    url = "sqlite:///" + str(tmp_path / "queue.sqlite")
    db = Store(url)
    setup(db, day * DAY)
    assert reserve_external(db, day - 1, 96) == 0
    assert reserve_external(db, day, 2) == 0
    assert db.get("outside_trials") == 96
    assert reserve_external(db, day, 96) == 3
    db.close()
    db = Store(url)
    setup(db, day * DAY)
    assert reserve_external(db, day, 3) == 3
    assert reserve_external(db, day + 1, 2) == 0
    assert db.get("outside_trials") == 99
    assert trial_family_size(db, "fresh", 8) == 107
    assert reserve_external(db, day + 1, 5) == 3
    assert db.get("outside_trials") == 102
    assert reserve_external(db, day + 1, 6) == 6
    assert db.get("outside_trials") == 105
    assert reserve_external(db, day + 2, 2) == 0
    assert trial_family_size(db, "next", 8) == 113
    db.close()


def test_external_slots_reduce_bulk_quota_before_fetch(monkeypatch):
    import pytest
    from datetime import date
    from ethlab.research import evaluate

    day = (date(2026, 12, 14) - date(1970, 1, 1)).days
    db = Store("sqlite:///:memory:")
    setup(db, day * DAY)
    monkeypatch.setattr("ethlab.research.history", lambda *args: pytest.fail("No free quota"))
    evaluate(db, day * DAY, Rules(trials_per_day=3), bulk=True)
    assert db.get("outside_trials") == 99
    db.close()
