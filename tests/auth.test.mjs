import test from "node:test";
import assert from "node:assert/strict";
import {issue,valid,equal,sameOrigin} from "../lib/auth.mjs";
const key="test-only-key".repeat(4);
test("owner sessions are signed, expire, and do not survive key rotation",()=>{
 const t=1700000000000, token=issue(key,t);
 assert.ok(valid(token,key,t));assert.ok(!valid(token+"x",key,t));assert.ok(!valid(token,key,t+43200000));
 assert.ok(!valid(token,key+"new",t));assert.throws(()=>issue("x",t));assert.ok(!equal("one","two"));
});
test("control writes require the same origin",()=>{
 for(const [origin,allowed] of [["https://example.com",true],["https://elsewhere.com",false],["null",false]]){
  assert.equal(sameOrigin(new Request("https://example.com/api/control",{headers:{origin}})),allowed);
 }
});
