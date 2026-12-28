import test from "node:test";
import assert from "node:assert/strict";
import {observePerpetual} from "../lib/perp-observation.mjs";

const hour = 3600000, now = 123 * hour + 30000;
const symbol = "ETHUSDT";
function data() {
  return [
    [[122*hour, "2000", "2010", "1990", "2001", "1500", 123*hour-1]],
    [{symbol, fundingTime: 120*hour, fundingRate: "-0.0001", markPrice: "1998"}],
    {symbol, time: now-1000, markPrice: "2002", indexPrice: "2003"},
    {symbol, time: now-200, bidPrice: "2001", askPrice: "2001.01", bidQty: "5", askQty: "8"}
  ];
}
const collect = rows => observePerpetual(async url => {
  const parsed = new URL(url);
  assert.equal(parsed.origin, "https://fapi.binance.com");
  assert.deepEqual(parsed.searchParams.getAll("symbol"), [symbol]);
  return Response.json(rows.shift());
}, () => now);

test("public futures sample keeps settled funding and the last full bar", async () => {
  const sample = await collect(data());
  assert.equal(sample.funding[0].rate, -.0001);
  assert.equal(sample.bar.t, 122*hour);
  assert.equal(sample.bidQty, 5);
});

test("crossed, stale, wrong-contract or incomplete data fail closed", async () => {
  for (const change of [
    r => r[3].bidPrice = "2010", r => r[3].time -= 13000,
    r => r[1][0].markPrice = null, r => r[2].symbol = "BTCUSDT",
    r => r[0][0][6]++, r => r[1][0].fundingTime -= 24*hour
  ]) {
    const rows = data();
    change(rows);
    await assert.rejects(collect(rows));
  }
});

test("a restricted endpoint stops the sample immediately", async () => {
  let calls = 0;
  await assert.rejects(observePerpetual(async () => {
    calls++;
    return new Response(null, {status: 451});
  }), {status: 451});
  assert.equal(calls, 1);
});

test("a recent quote before the closed bar boundary cannot price the next hour", async () => {
  const end = 123 * hour;
  for (const field of [2, 3]) {
    const rows = data();
    rows[2].time = rows[3].time = end + 100;
    rows[field].time = end - 1;
    await assert.rejects(observePerpetual(async () => Response.json(rows.shift()),
      () => end + 250), /Stale snapshot/);
  }
});

test("reject internal gaps in the returned funding history", async () => {
  const rows = data();
  rows[1].unshift({...rows[1][0], fundingTime: 104 * hour});
  await assert.rejects(collect(rows), /Funding gap/);
});
