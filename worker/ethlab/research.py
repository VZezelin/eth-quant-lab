import hashlib
import json
import math
import time
from dataclasses import replace
from datetime import date, timedelta
import numpy as np
from .config import DAY, MINUTE, START, SEED_CASH
from .db import enc,now_ms
from .execution import Account,simulate
from .market import history
from .flow import HORIZONS, SHORT_HORIZONS, DEVELOPMENT
from .strategy import COMBINATIONS, SLOW_HOURS, TURNOVER_RULES, Spec, candidates, context, targets, fit_model, rule_key

HOUR=60*MINUTE
WARM=192
EMBARGO=48*HOUR
HOLDOUT=90*DAY
ENGINE="spot-close-latency-v2"
BASE=[Spec("cash"),Spec("hold"),Spec("ema")]
FLOW_STUDIES = tuple(Spec(name, hours, 96) for name, hours in HORIZONS.items())
SHORT_STUDIES = tuple(Spec(name, hours, 120) for name, hours in SHORT_HORIZONS.items())
SLOW_STUDIES = tuple(Spec(name, hours, 72) for name, hours in SLOW_HOURS.items())
TURNOVER_STUDIES = tuple(Spec(name, 6, 24) for name in TURNOVER_RULES)
REGIME_RETURN = Spec("regime_return", 6, 120, .50)
STUDIES = (
    Spec("shock_follow", 24, 120, 1.5), Spec("absorption", 12, 96, 2.0),
    Spec("connors_pullback", 5, 150), Spec("nr7_break", 24, 96),
    Spec("moving_restart", 36, 80), Spec("quiet_channel", 24, 96),
    Spec("volume_acceptance", 48, 72, 1.5), Spec("flush_recovery", 24, 48, 2.0),
)

def stable_seed(key):
    return int.from_bytes(hashlib.sha256(str(key).encode()).digest()[:4],"big")

def register(db,s,method,parent,t):
    db.sql("INSERT INTO versions VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",(s.id,t,enc(s.payload()),parent,method))

def account(db,s,role,t):
    register(db,s,"benchmark" if role=="reference" else "qualified",None,t)
    db.sql("INSERT INTO accounts VALUES (?,?,?,?) ON CONFLICT DO NOTHING",(s.id,role,t,enc(Account().__dict__)))

def causal(x,s):
    # An exchange outage starts a new indicator warm-up.
    import pandas as pd
    ids=x.t.diff().ne(HOUR).cumsum()
    if x.empty:
        return pd.Series(dtype=float)
    return pd.concat([targets(g,s) for _,g in x.groupby(ids,sort=False)]).reindex(x.index)

def compact(m):
    return {k:v for k,v in m.items() if k!="daily_returns"}

def run(x,s,a,b,r,bench=False):
    z=x[(x.t>=a-WARM*HOUR)&(x.t<b)].reset_index(drop=True)
    choose=z.t>=a
    y=z[choose]
    expected=(b-a)//HOUR
    if expected<=0 or len(y)<.97*expected or y.empty or int(y.t.min())>a+4*HOUR or int(y.t.max())<b-4*HOUR:
        raise ValueError("Insufficient contiguous coverage for evaluation")
    signal=causal(z,s)
    return simulate(y,signal[choose],s,r,benchmark=bench)

def bootstrap(daily, seed, n=1024, *, multiplicity=1, cpu_deadline=None):
    """Circular block bootstrap with a prespecified, multiplicity-aware null sample."""
    v = np.asarray(daily, dtype=float)
    if len(v) < 12:
        return dict(p=1., lower_return=None, drawdown95=None, draws=0, p_status="insufficient_data")
    if n < 1 or multiplicity < 1 or not np.isfinite(v).all():
        raise ValueError("Invalid bootstrap inputs")
    # The smallest adjusted p-value stays below 0.01 as the search grows.
    planned = max(n, 100 * multiplicity)
    block = max(3, round(len(v) ** (1 / 3)))
    blocks = math.ceil(len(v) / block)
    last = len(v) - (blocks - 1) * block
    rng = np.random.default_rng(seed)
    extended = np.r_[v, v[:block-1]]
    windows = np.lib.stride_tricks.sliding_window_view(extended, block)
    block_sums = windows.sum(axis=1)
    last_sums = windows[:, :last].sum(axis=1)
    # Centering the null returns is equivalent to comparing an uncentered
    # resampled sum with twice the observed sum.
    null_threshold = 2 * v.sum()
    hits = draws = 0
    returns, drawdowns = [], []
    status = "complete"
    while draws < planned:
        count = min(256, planned - draws)
        starts = rng.integers(len(v), size=(count, blocks))
        sums = block_sums[starts[:, :-1]].sum(axis=1) + last_sums[starts[:, -1]]
        hits += int(np.count_nonzero(sums >= null_threshold))
        risk_count = min(count, max(0, n - draws))
        if risk_count:
            paths = windows[starts[:risk_count]].reshape(risk_count, -1)[:, :len(v)]
            equity = np.cumprod(1 + paths, axis=1)
            peaks = np.maximum(1., np.maximum.accumulate(equity, axis=1))
            returns.extend(equity[:, -1] - 1)
            drawdowns.extend(np.max(1 - equity / peaks, axis=1))
        draws += count
        if n <= draws < planned:
            if (hits + 1) * multiplicity >= .05 * (planned + 1):
                status = "rejection_certain"
                break
            if cpu_deadline is not None and time.process_time() >= cpu_deadline:
                status = "cpu_budget"
                break
    # With unfinished draws even the upper bound assumes all unseen draws hit.
    # This never admits a strategy on a favorable interim estimate.
    return dict(p=(1 + hits + planned - draws) / (1 + planned),
                p_lower=(1 + hits) / (1 + planned), p_status=status,
                draws=draws, planned_draws=planned, risk_draws=n,
                lower_return=float(np.quantile(returns, .05)),
                drawdown95=float(np.quantile(drawdowns, .95)))

def trial_family_size(db, group, planned):
    """Freeze the correction before validation, including across process restarts."""
    key = "trial_family/" + group
    with db.tx():
        size = db.get(key)
        if size is None:
            previous = db.rows("SELECT version FROM experiments WHERE stage='validation' AND id NOT LIKE ?",
                               (group + "/%",))
            # Completed development replays count even while waiting for a worker slot.
            manifest = db.get("manifest/" + group)
            reserved = 0
            if manifest is not None:
                accounted = {row["version"] for row in previous}
                accounted.update(Spec(**payload).id for payload, _, _ in manifest)
                reserved = sum(s.id not in accounted for s in STUDIES + FLOW_STUDIES + SLOW_STUDIES)
            # Conservatively charge every screened parameter draw, including repeats.
            screens = db.rows("SELECT v FROM kv WHERE k LIKE ?", ("screen/bulk-%",))
            screened = sum(json.loads(row["v"])["variants"] for row in screens)
            size = len(previous) + planned + reserved + screened + db.get("outside_trials", 0)
            db.set(key, size)
    return size

def score(m):
    return min(4.,max(-4.,m.get("sharpe") or 0.))*.10 + m["net_return"] - 1.7*m["drawdown"] - .0001*m["turnover"]

SELECTION = "stress-activity-v3"


def stress_rules(r):
    return replace(r, spread_bps=r.spread_bps*2, slippage_bps=r.slippage_bps*2,
                   taker_bps=r.taker_bps*1.5, maker_bps=r.maker_bps*1.5)


def training_profile(base, stressed, rules):
    blocks = np.array_split(np.asarray(stressed["daily_returns"], dtype=float), 3)
    returns = [float(np.prod(1 + block) - 1) for block in blocks]
    eligible = (base["net_return"] > 0 and min(returns) > 0
                and max(base["drawdown"], stressed["drawdown"]) < rules.max_drawdown
                and base["max_closes_30d"] >= rules.paper_min_closes)
    return dict(protocol=SELECTION, rules=rules.json(), stressed_blocks=returns,
                stress_drawdown=stressed["drawdown"], parent_eligible=bool(eligible),
                score=min(returns) - stressed["drawdown"])


def training_history(db, start, end, rules):
    rows = db.rows("SELECT e.result, v.spec FROM experiments e JOIN versions v ON v.id=e.version "
                   "WHERE e.stage='training' AND e.from_t=? AND e.to_t=? "
                   "ORDER BY e.ts DESC,e.id DESC LIMIT 80", (start, end))
    recent, parents = [], set()
    for row in rows:
        spec = Spec(**json.loads(row["spec"]))
        metrics = json.loads(row["result"])
        profile = metrics.get("training_profile") or {}
        current = profile.get("protocol") == SELECTION and profile.get("rules") == rules.json()
        rank = None
        if current:
            # Idle rules once outranked every active rule losing money in stress.
            # Penalize missing activity by the fraction of the risk budget it misses.
            activity = min(1., metrics.get("max_closes_30d", 0) / rules.paper_min_closes)
            rank = profile["score"] - rules.max_drawdown * (1 - activity)
        recent.append((spec, rank))
        if current and profile["parent_eligible"]:
            parents.add(spec.id)
    return recent, parents


def perturb(s, factor, train):
    """Vary an effective dimension, including for rules that ignore fast."""
    if factor == 1.:
        return replace(s, weights=fit_model(train,s.fast,s.slow)) if s.family=="ml" else s
    params = json.loads(rule_key(s))
    if "fast" in params:
        f = max(3, min(s.slow-1, round(s.fast*factor)))
        if f != s.fast:
            return replace(s, fast=f, weights=fit_model(train,f,s.slow) if s.family=="ml" else ())
    if "slow" in params:
        n = max(s.fast+1, min(160, round(s.slow*factor)))
        if n != s.slow:
            return replace(s, slow=n, weights=fit_model(train,s.fast,n) if s.family=="ml" else ())
    if "level" in params:
        return replace(s, level=max(.25, min(3., round(s.level*factor, 6))))
    return s  # no valid perturbation at the boundary, fails the distinctness gate


def walk_forward(x,s,a,cutoff,r):
    """Fit/select on an expanding past, embargo, then trade the next untouched fold."""
    results=[]
    for i in range(3):
        left=cutoff-(3-i)*90*DAY
        train_end=left-EMBARGO
        prefix=x[(x.t>=a)&(x.t<train_end)]
        choices=[]
        for factor in (.85,1.,1.15):
            fitted=perturb(s,factor,prefix)
            training,_,_=run(x,fitted,a,train_end,r)
            choices.append((score(training),fitted))
        training_score,selected=max(choices,key=lambda item:item[0])
        m,_,_=run(x,selected,left,left+90*DAY,r)
        results.append({"train_from":a,"train_to":train_end,"test_from":left,"test_to":left+90*DAY,
                        "selected":selected.payload(),"training_score":training_score,"metrics":compact(m)})
    return {"protocol":"expanding-purged-v1","folds":results,"positive_folds":sum(v["metrics"]["net_return"]>0 for v in results)}

def record(db,s,stage,a,b,result,t,group=""):
    ident=f"{group}/{s.id}/{stage}/{a}/{b}"
    db.sql("INSERT INTO experiments VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",(ident,s.id,stage,t,a,b,enc(result)))

def setup(db,t):
    with db.tx():
        # Session spot (1), session pair (2), turn of month (2), reclaim (3)
        # and two perpetual directions for each of the eight fixed spot rules.
        # Two cross-market rules each add one spot and two perpetual trials.
        # Reserve both derivatives directions for every additional event.
        external_count = 8 + 2 * len(STUDIES) + 6 + 2 * len(FLOW_STUDIES)
        # The four shorter entries failed development. Charge all three
        # directions even though none will enter the validation queue.
        external_count += 3 * len(SHORT_STUDIES)
        # Frozen Aroon clock screen: one spot and two matched USD-M directions.
        external_count += 3
        # inventory-v1, short-horizon-v1 and net-hurdle-v1. Each frozen
        # signal was screened on spot and in both USD-M directions.
        external_count += 3 * (4 + 4 + 1)
        if db.get("outside_trials", 0) < external_count:
            db.set("outside_trials", external_count)
        if not db.get("intraday_search_configured"):
            settings = db.get("rules", {})
            if settings.get("trials_per_day", 6) == 6:
                db.set("rules", {**settings, "trials_per_day": 32})
            db.set("intraday_search_configured", True)
        if not db.get("hourly_search_configured"):
            settings = db.get("rules", {})
            if settings.get("trials_per_day") == 32:
                db.set("rules", {**settings, "trials_per_day": 96})
            db.set("hourly_search_configured", True)
    if db.get("design_cutoff") is None:
        db.set("design_cutoff",t//DAY*DAY-HOLDOUT)
    for s in BASE:
        account(db,s,"reference",t)
    from .bookstudy import reserve
    reserve(db,t)

def distinct_trials(db, proposals, count):
    """Retain proposal priority and consult only identities, never validation returns."""
    rows = db.rows("SELECT spec FROM versions WHERE id IN "
                   "(SELECT version FROM experiments WHERE stage='validation')")
    seen = {rule_key(Spec(**json.loads(row["spec"]))) for row in rows}
    chosen, deferred, per_family = [], [], {}
    for payload, method, parent in proposals:
        key = rule_key(Spec(**payload))
        if key in seen:
            continue
        seen.add(key)
        family = payload["family"]
        # Prefer breadth to repeated mutations of the same high-scoring parent.
        # Use overflow only when the deterministic refill stream runs dry.
        if per_family.get(family, 0) >= 2:
            deferred.append((payload, method, parent))
            continue
        per_family[family] = per_family.get(family, 0) + 1
        chosen.append((payload, method, parent))
        if len(chosen) == count:
            break
    return chosen + deferred[:count-len(chosen)]


# Earliest UTC date, identifier and indivisible number of external trial slots.
EXTERNAL_QUEUE = (
    (date(2026, 12, 14), "oi-participation-v1", 3),
    (date(2026, 12, 15), "daily-lag-v1", 3),
    (date(2026, 12, 15), "position-breadth-v1", 3),
    (date(2026, 12, 16), "settlement-crowding-v1", 3),
    (date(2026, 12, 16), "mark-excursion-v1", 3),
    (date(2026, 12, 19), "coppock-turn-v1", 3),
    (date(2026, 12, 19), "vwap-convergence-v1", 3),
    (date(2026, 12, 20), "direction-event-v1", 3),
    (date(2026, 12, 20), "taker-price-split-v1", 3),
    (date(2026, 12, 21), "range-liquidity-v1", 3),
    (date(2026, 12, 22), "jump-share-v1", 3),
    (date(2026, 12, 23), "turnover-clock-pairs-v1", 4),
    (date(2026, 12, 24), "negative-volume-index-v1", 3),
    (date(2026, 12, 25), "gravity-turn-v1", 3),
    (date(2026, 12, 26), "reversal-gap-v1", 3),
    (date(2026, 12, 28), "usdm-impulse-v1", 2),
)


def reserve_external(db, day, available):
    """Charge ready offline screens once. Return slots occupied on this UTC day."""
    today = date(1970, 1, 1) + timedelta(days=day)
    messages = []
    with db.tx():
        if db.pg:
            db.sql("SELECT pg_advisory_xact_lock(575621913)")
        ledger = db.get("external_reservations", {})
        occupied = sum(item["slots"] for item in ledger.values() if item["day"] == day)
        for start, study, slots in EXTERNAL_QUEUE:
            if start > today or study in ledger or occupied + slots > available:
                continue
            occupied += slots
            total = db.get("outside_trials", 0) + slots
            ledger[study] = {"day": day, "slots": slots, "outside_trials": total}
            db.set("outside_trials", total)
            db.set("external_reservations", ledger)
            db.event("external_reservation", f"{study} reserved {slots} trials on {today}")
            messages.append({"study": study, **ledger[study]})
    for message in messages:
        print("EXTERNAL_RESERVATION", enc(message), flush=True)
    return occupied


def bulk_available(t, limit, completed, reserved):
    """Release up to eight slots per two hours with catch-up, within the daily cap."""
    released = 8 * (1 + (t % DAY) // (2 * HOUR))
    return max(0, min(8, min(released, limit - reserved) - completed))


def evaluate(db,t,r,*,bulk=False):
    start_cpu=time.process_time()
    cutoff=db.get("design_cutoff")
    if cutoff is None:
        return
    day = t // DAY
    windows = 24 if r.trials_per_day > 32 else 8
    slot = (t % DAY) // (DAY // windows)
    batch = f"g{day}h{slot}" if windows == 24 else f"g{day}s{slot}"
    if bulk:
        batch = f"bulk-{t // (15*MINUTE)}"
    pending = db.get("research_pending_batch")
    if pending and pending["day"] == day:
        batch = pending["batch"]
    pilot = (not pending and r.trials_per_day == 96 and not db.get("combination_pilot_v1")\
             and bool(db.val("SELECT count(*) FROM experiments WHERE stage='benchmark'")))
    if pilot:
        batch = f"combo1-{day}"
    if db.get("completed_generation") == batch or db.get("finished/" + batch):
        return
    key = "manifest/" + batch
    saved = db.get(key)
    if saved is None:
        used = db.val("SELECT count(*) FROM experiments WHERE stage='validation' AND ts>=? AND ts<?",
                      (day * DAY, (day + 1) * DAY))
        # A saved manifest already owns its slots. Never reserve partway through it.
        reserved = reserve_external(db, day, r.trials_per_day - used)
        used += reserved
        quota = (slot + 1) * r.trials_per_day // windows
        count = min(math.ceil(r.trials_per_day / windows), quota - used)
        if pilot:
            count = min(len(COMBINATIONS), r.trials_per_day - used)
        if bulk and not pilot:
            count = bulk_available(t, r.trials_per_day, used - reserved, reserved)
        if count <= 0:
            return
    a=max(START,cutoff-3*365*DAY); train_end=cutoff-270*DAY-EMBARGO
    x=history(db,"1h",a-WARM*HOUR,cutoff)
    if len(x)<(cutoff-a)/HOUR*.97 or int(x.t.max())<cutoff-4*HOUR:
        return
    prior, parent_ids = training_history(db, a, train_end, r)
    for s in BASE:
        if db.val("SELECT count(*) FROM experiments WHERE stage='benchmark' AND version=?",(s.id,))==0:
            m,_,_=run(x,s,train_end+EMBARGO,cutoff,r,bench=s.family in ("cash","hold"))
            record(db,s,"benchmark",train_end+EMBARGO,cutoff,compact(m),t)
    train=x[x.t<train_end]
    ml_ok=bool(db.val("SELECT count(*) FROM experiments WHERE stage='benchmark' AND version=?",(BASE[2].id,))) and len(prior)>=24
    # Persist the whole candidate list before running any trials, including after restarts.
    if saved is None:
        def draws(key):
            for spec, method, parent in candidates(stable_seed(key), prior, train, count, ml_ok,
                                                    train.imb.notna().mean() > .97, parent_ids=parent_ids):
                yield spec.payload(), method, parent

        saved = list(draws(batch))
        if batch.startswith("bulk-"):
            from .screen import bounded_screen
            best, summary = bounded_screen(db,train,stable_seed(batch),r,4)
            tested = {row["version"] for row in db.rows("SELECT version FROM experiments WHERE stage='validation'")}
            studies = [(s.payload(), "registered_v1", None) for s in STUDIES if s.id not in tested]
            ordered = sorted(FLOW_STUDIES, key=lambda s: not DEVELOPMENT.get(s.id, {}).get("positive"))
            flow = [(s.payload(), "flow_v1", None) for s in ordered if s.id not in tested]
            # Reserve half of a regular batch for the existing research stream.
            flow_slots = min(len(flow), count // 2)
            if count == 1 and not studies:
                flow_slots = 1
            slow = [(s.payload(), "slow_spot_v1", None) for s in SLOW_STUDIES if s.id not in tested]
            turnover = [(s.payload(), "turnover_clock_v1", None) for s in TURNOVER_STUDIES if s.id not in tested]
            regime = [] if REGIME_RETURN.id in tested else [(REGIME_RETURN.payload(), "regime_return_v1", None)]
            ranked = slow + turnover + regime + flow[:flow_slots] + studies + [(s.payload(), "train_screen", None) for s in best]
            # Keep the family exploration slot when the screen supplies finalists.
            saved = ranked + saved[-1:] + saved[:-1]
        if batch.startswith("combo1-"):
            saved = [(Spec(family).payload(), "combination_pilot", None) for family in COMBINATIONS[:count]]
        # Only consume fallback draws when a duplicate would waste a slot.
        # Do this once, before the immutable manifest is saved.
        def proposals(initial):
            yield from initial
            if not pilot:
                for retry in range(3):
                    yield from draws(f"{batch}/refill/{retry}")

        saved = distinct_trials(db, proposals(saved), count)
        with db.tx():
            if batch.startswith("bulk-"):
                db.set("screen/"+batch,summary)
                print(f"BULK_SCREEN {batch} {summary}",flush=True)
            db.set("selection/" + batch, SELECTION)
            db.set(key,saved)
            db.set("research_pending_batch", {"day": day, "batch": batch})
    # An interrupted manifest completes under its original admission rules.
    protocol = db.get("selection/" + batch, "diverse-v2")
    altered = stress_rules(r)
    multiplicity=trial_family_size(db,batch,len(saved))
    rg=context(x)
    edges = [cutoff - n * 90 * DAY for n in (3, 2, 1)]
    windows = [(edge + EMBARGO, edge + 90 * DAY) for edge in edges]
    # Each validation fold restarts flat, so its benchmarks need the same reset.
    benchmarks = [
        {spec.family: run(x, spec, left, right, r, bench=True)[0]["net_return"]
         for spec in BASE[:2]}
        for left, right in windows
    ]
    for payload,method,parent in saved:
        if time.process_time()-start_cpu>r.research_cpu_seconds: return
        s=Spec(**payload)
        if db.val("SELECT count(*) FROM experiments WHERE version=? AND stage='validation'",(s.id,)): continue
        m,_,_=run(train,s,a,train_end,r)
        training = {**compact(m), "score": score(m)}
        if protocol == SELECTION:
            stressed, _, _ = run(train, s, a, train_end, altered)
            training["training_profile"] = training_profile(m, stressed, r)
        folds=[]; daily=[]; regime_days={"bull":[],"bear":[],"range":[],"volatile":[]}
        for (left, right), benchmark in zip(windows, benchmarks):
            fm, _, _ = run(x, s, left, right, r)
            fm["benchmarks"] = benchmark
            folds.append(compact(fm)); daily.extend(fm["daily_returns"])
            ix=x[(x.t>=left)&(x.t<right)].index.to_numpy()
            by=x.loc[ix,"t"].to_numpy()//DAY
            ends=np.r_[np.where(by[1:]!=by[:-1])[0],len(by)-1]
            for rr,idx in zip(fm["daily_returns"],ix[ends]):
                regime_days[rg[idx]].append(float(rr))
        stress=bootstrap(daily,stable_seed(s.id),multiplicity=multiplicity,
                         cpu_deadline=start_cpu+r.research_cpu_seconds)
        if stress["p_status"]=="cpu_budget":
            return
        sm,_,_=run(x,s,cutoff-90*DAY+EMBARGO,cutoff,altered)
        neighbors=[]
        variants=[perturb(s,factor,train) for factor in (.85,1.15)]
        different=len({rule_key(v) for v in [s,*variants]})==3
        for neighbor in variants:
            nm,_,_=run(x,neighbor,cutoff-90*DAY+EMBARGO,cutoff,r)
            neighbors.append(nm["net_return"])
        adjusted=min(1.,stress["p"]*max(1,multiplicity))
        passed=(sum(f["net_return"]>0 for f in folds)>=2 and sum(f["closes"] for f in folds)>=12 and
                adjusted<.05 and max(f["drawdown"] for f in folds)<r.max_drawdown and sm["net_return"]>0 and
                different and min(neighbors)>0 and (stress["lower_return"] or 0)>0 and stress["drawdown95"]<r.max_drawdown)
        wf=walk_forward(x,s,a,cutoff,r)
        passed=passed and wf["positive_folds"]>=2
        max_closes = max(f["max_closes_30d"] for f in folds)
        if protocol == SELECTION:
            passed = passed and max_closes >= r.paper_min_closes
        development = DEVELOPMENT.get(s.id)
        if s.family in HORIZONS:
            passed = (passed and development is not None and development["positive"] and
                      development["stressed"] and development["drawdown"] < r.max_drawdown)
        res={"passed":bool(passed),"selection_protocol":"expanding-purged-v1","folds":folds,"monte_carlo":stress,"adjusted_p":adjusted,"multiplicity":multiplicity,
             "regimes":{k:{"days":len(v),"mean_daily":float(np.mean(v)) if v else None} for k,v in regime_days.items()},
             "neighbor_returns":neighbors,"neighbor_ids":[v.id for v in variants],"distinct_neighbors":different,
             "walk_forward_positive":wf["positive_folds"],"stress_return":sm["net_return"],"engine":ENGINE,"search_protocol":protocol,"rules":r.json(),"score":float(np.mean([score(f) for f in folds]))}
        with db.tx():
            register(db,s,method,parent,t)
            record(db,s,"training",a,train_end,training,t,batch)
            record(db,s,"walk_forward",a,cutoff,wf,t,batch)
            record(db,s,"validation",train_end+EMBARGO,cutoff,res,t,batch)
        print("VALIDATION_RESULT", enc({
            "batch": batch, "version": s.id, "passed": bool(passed), "development": development,
            "net": [round(f["net_return"], 6) for f in folds],
            "closes": sum(f["closes"] for f in folds),
            "turnover": [f["turnover"] for f in folds],
            "fees": [f["fees"] for f in folds],
            "search_protocol": protocol, "max_closes_30d": max_closes,
            "benchmarks": benchmarks,
            "parent_eligible": training.get("training_profile", {}).get("parent_eligible"),
            "half_spread_usdt": [f["half_spread_usdt"] for f in folds],
            "slippage_usdt": [f["slippage_usdt"] for f in folds],
            "rounding_usdt": [f["rounding_usdt"] for f in folds],
            "worst_dd": max(f["drawdown"] for f in folds),
            "stress": sm["net_return"], "worst_neighbor": min(neighbors), "distinct_neighbors": different,
            "walk_forward_positive": wf["positive_folds"], "trials": multiplicity,
            "p_status": stress["p_status"], "adjusted_p_upper": adjusted,
            "lower_return": stress["lower_return"], "drawdown95": stress["drawdown95"],
        }), flush=True)
    with db.tx():
        if db.get("completed_generation")==batch:return
        fresh=[x for x in db.rows("SELECT version,result FROM experiments WHERE stage='validation' AND id LIKE ?",(batch+"/%",)) if json.loads(x["result"])["passed"]]
        if fresh:
            members=[f["version"] for f in sorted(fresh,key=lambda z:-json.loads(z["result"])["score"])[:r.max_active]]
            last=db.val("SELECT max(end_t) FROM cohorts")
            from .bookstudy import control_start
            left=control_start(db,cutoff if last is None else max(last,(day+1)*DAY))
            db.sql("INSERT INTO cohorts VALUES (?,?,?,?,0) ON CONFLICT DO NOTHING",(left,left+HOLDOUT,enc(members),t))
        if batch.startswith("combo1-"):
            db.set("combination_pilot_v1", True)
        db.set("finished/" + batch, True)
        if not batch.startswith("combo1-"):
            db.set("completed_generation",batch)
        db.set("research_pending_batch", None)
        db.event("generation",f"{len(saved)} proposed; {len(fresh)} passed validation")
        db.set("last_research_cpu_s",round(time.process_time()-start_cpu,2))
    print(f"RESEARCH_WINDOW {batch} proposed={len(saved)} passed={len(fresh)}", flush=True)


def open_holdouts(db,t,r):
    row=db.row("SELECT * FROM cohorts WHERE used=0 AND end_t<=? ORDER BY start_t LIMIT 1",(t,))
    if not row: return
    a,b=row["start_t"],row["end_t"]; ids=json.loads(row["members"])
    data=history(db,"1h",a-WARM*HOUR,b)
    if len(data)<(b-a)/HOUR*.97: return
    results=[]
    base={}
    for s in BASE:
        m,_,_=run(data,s,a,b,r,bench=s.family in ("cash","hold"));base[s.family]=compact(m)
    for ident in ids:
        s=Spec(**json.loads(db.val("SELECT spec FROM versions WHERE id=?",(ident,))))
        m,_,_=run(data,s,a,b,r)
        mc=bootstrap(m["daily_returns"],stable_seed(ident+str(a)),multiplicity=len(ids))
        z=compact(m)
        z.update(benchmarks=base,monte_carlo=mc,passed=bool(m["net_return"]>0 and m["drawdown"]<r.max_drawdown and m["closes"]>=4 and mc["p"]*len(ids)<.05))
        results.append((s,z))
    with db.tx():
        if db.sql("UPDATE cohorts SET used=1 WHERE start_t=? AND used=0",(a,)).rowcount!=1: return
        for s,z in results:
            record(db,s,"holdout",a,b,z,t)
            if z["passed"] and db.val("SELECT count(*) FROM accounts WHERE role IN ('challenger','champion')")<r.max_active:
                account(db,s,"challenger",t)
                db.event("admission",s.id+" passed one-use holdout",t)
