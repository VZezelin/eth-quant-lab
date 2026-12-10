"""Append expanding-window diagnostics for previously evaluated immutable versions."""
import contextlib
import json
import time
from ethlab.config import Rules,runtime_url
from ethlab.db import Store,now_ms
from ethlab.market import history
from ethlab.research import HOUR,WARM,record,walk_forward
from ethlab.strategy import Spec

def main():
    t=now_ms()
    with contextlib.closing(Store(runtime_url())) as db:
        if db.pg and not db.val("SELECT pg_try_advisory_lock(718731045)"):
            raise SystemExit("Active worker owns ledger")
        start=time.process_time()
        trials=db.rows("""SELECT v.id,v.spec,t.from_t,e.to_t,e.result FROM versions v
                JOIN experiments t ON v.id=t.version AND t.stage='training'
                JOIN experiments e ON v.id=e.version AND e.stage='validation'
                WHERE NOT EXISTS(SELECT 1 FROM experiments w WHERE w.stage='walk_forward' AND w.version=v.id)
                ORDER BY e.ts,v.id LIMIT 24""")
        completed=[]
        x=None
        for row in trials:
            rules=Rules.load(json.loads(row["result"]).get("rules",{}))
            if time.process_time()-start>=rules.research_cpu_seconds:break
            key=(row["from_t"],row["to_t"])
            if x is None or key!=previous:
                x=history(db,"1h",key[0]-WARM*HOUR,key[1])
            previous=key
            spec=Spec(**json.loads(row["spec"]))
            result=walk_forward(x,spec,*key,rules)
            with db.tx():
                record(db,spec,"walk_forward",*key,result,t,"supplement")
            completed.append({"version":spec.id,"positive_folds":result["positive_folds"]})
        print(json.dumps({"completed":completed,"cpu_s":round(time.process_time()-start,2)}))

if __name__=="__main__":main()
