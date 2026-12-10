"""A prospective research period for features that never existed in the exchange archives."""
import json
import time
import numpy as np
from .config import DAY
from .db import enc
from .market import history
from .strategy import Spec
from .research import HOUR,EMBARGO,HOLDOUT,WARM,run,compact,record,register,score,bootstrap,stable_seed,trial_family_size

def reserve(db,t):
    if db.get("book_study"): return
    latest=db.val("SELECT max(end_t) FROM cohorts") or 0
    start=max(latest,(t//DAY+1)*DAY)
    db.set("book_study",{"start":start,"end":start+150*DAY,"registered":t})

def control_start(db,left):
    study=db.get("book_study")
    if study and left<study["end"] and left+HOLDOUT>study["start"]:
        return study["end"]
    return left

def consider(db,t,r):
    reserve(db,t);w=db.get("book_study")
    if t<w["end"]:return
    a,b=w["start"],w["end"]
    data=history(db,"1h",a-WARM*HOUR,b)
    observed=data[(data.t>=a)&(data.t<b)]
    covered=len(observed)>=(b-a)/HOUR*.97 and observed.imb.notna().mean()>=.97
    passed=[]
    if covered:
        train_end=a+60*DAY
        group=f"book/{a}"
        multiple=trial_family_size(db,group,2)
        deadline=time.process_time()+r.research_cpu_seconds
        rng=np.random.default_rng(stable_seed(a))
        for k in range(2):
            s=Spec("imbalance",int(rng.integers(6,20)),int(rng.integers(34,75)),round(float(rng.uniform(.65,1.9)),2),"none" if k==0 else "trend")
            register(db,s,"prospective-book",None,t)
            train,_,_=run(data,s,a,train_end,r);record(db,s,"training",a,train_end,{**compact(train),"score":score(train)},t,group)
            folds=[];daily=[]
            for j in range(3):
                left=train_end+j*30*DAY;right=left+30*DAY
                m,_,_=run(data,s,left+EMBARGO,right,r);folds.append(compact(m));daily+=m["daily_returns"]
            stress=bootstrap(daily,stable_seed(s.id),multiplicity=multiple,cpu_deadline=deadline)
            if stress["p_status"]=="cpu_budget":return
            from dataclasses import replace
            stressed=replace(r,spread_bps=2*r.spread_bps,slippage_bps=2*r.slippage_bps,taker_bps=1.5*r.taker_bps)
            sm,_,_=run(data,s,train_end+EMBARGO,b,stressed)
            neighbors=[run(data,replace(s,level=s.level*f),train_end+EMBARGO,b,r)[0]["net_return"] for f in (.9,1.1)]
            select=bool(sum(m["net_return"]>0 for m in folds)>=2 and sum(m["closes"] for m in folds)>=12 and
                        stress["p"]*multiple<.05 and (stress["lower_return"] or 0)>0 and stress["drawdown95"]<r.max_drawdown
                        and sm["net_return"]>0 and min(neighbors)>0)
            val={"passed":select,"score":float(np.mean([score(m) for m in folds])),"folds":folds,"regimes":{},"monte_carlo":stress,
                 "book_coverage":float(observed.imb.notna().mean()),"multiplicity":multiple,"adjusted_p":min(1.,stress["p"]*multiple),"stress_return":sm["net_return"],"neighbor_returns":neighbors}
            record(db,s,"validation",train_end+EMBARGO,b,val,t,group)
            if select:passed.append(s.id)
    with db.tx():
        if passed:
            left=max((t//DAY+1)*DAY,db.val("SELECT max(end_t) FROM cohorts") or 0)
            db.sql("INSERT INTO cohorts VALUES (?,?,?,?,0) ON CONFLICT DO NOTHING",(left,left+HOLDOUT,enc(passed),t))
        db.event("book_study","Finished prospective order-book study" if covered else "Insufficient observed spot depth for this prospective window",t)
        db.set("book_study",None)
        reserve(db,t)
