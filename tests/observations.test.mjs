import test from "node:test";
import assert from "node:assert/strict";
import {observationStatus,portfolioGroup} from "../lib/observations.mjs";

const t=1797343519235;
const worker={asof:t,source:"worker",heartbeat:{t},book:{t},market_ready:true,
              rules:{max_age_s:12},stream:{state:"connected",t:t-1}};
test("market freshness is independent of the heartbeat",()=>{
  assert.equal(observationStatus(worker,t+12000).market,true);
  assert.equal(observationStatus(worker,t+12001).market,false);
  assert.equal(observationStatus(worker,t+12001).live,true);
  assert.equal(observationStatus(worker,t+90000).live,false);
  assert.equal(observationStatus(worker,t-1).live,false);
  for (const change of [{kill:true},{stream:{state:"connected",t:t+1}},
           {stream:{state:"reconnecting"}},{book:null},{market_ready:false}])
    assert.equal(observationStatus({...worker,...change},t+500).market,false);
});

test("scheduled snapshots cannot imply live prices or a stopped worker",()=>{
  const saved={...worker,source:"checkpoint",run_mode:"railway"};
  assert.equal(observationStatus(saved,t+5).market,false);
  assert.deepEqual(observationStatus(saved,t+39*60000).warnings,[]);
  assert.equal(observationStatus(saved,t+41*60000).status,"Checkpoint overdue");
  assert.equal(observationStatus({...saved,source:"scheduled"},t+3*3600000).status,"Daily research");
  assert.match(observationStatus({...saved,spot_status:"stale_book"},t).warnings[0],/stale book/);
});

test("ledger groups preserve diagnostics even with unexpected roles",()=>{
  assert.equal(portfolioGroup("x","retired"),"Strategy");
  assert.equal(portfolioGroup("diagnostic/x","challenger"),"Diagnostic");
  assert.equal(portfolioGroup("x","diagnostic_done"),"Diagnostic");
  assert.equal(portfolioGroup("x","reference"),"Reference");
  assert.equal(portfolioGroup("x"),"Unknown");
});
