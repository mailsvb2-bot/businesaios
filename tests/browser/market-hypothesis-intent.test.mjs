import test from "node:test";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {readFileSync} from "node:fs";
import {exactMarketSelection, marketAttempt, marketAttemptReadback, marketObservationIdentity}
  from "../../frontend/src/marketObservationIntent.mjs";

const scope = {tenantId:"tenant-fixture",businessId:"business-fixture"};
const fixture = (hints={}, extra={}) => ({
  actor_id:"owner-a",saved_hypothesis_ids:[],
  action_hints:{market_opportunity_id:"o-1",market_review_revision:"r-1",market_evidence_id:"e-1",
    review_key:"market:e-1:o-1:r-1:qualified:12:40",market_source_url:"https://github.com/example/appointments",
    loss_stage:"qualified",loss_count:12,lead_count:40,advisory_only:true,budget_minor:0,external_writes:false,buyer_demand_verified:false,scope:"BUSINESS",...hints},...extra
});
const snapshot = (rows, extra={}) => ({tenant_id:scope.tenantId,business_id:scope.businessId,opportunities:rows,buyer_demand_verified:false,write_actions_enabled:false,...extra});
const initial = fixture();
const key = "market-funnel-" + createHash("sha256").update(initial.action_hints.review_key).digest("hex");
const attempt = marketAttempt({...scope,row:initial,key});

test("exact frozen attempt retains identical request and key", () => {
  const identity=marketObservationIdentity(initial);
  assert.equal(exactMarketSelection(identity,[fixture()]),identity);
  assert.equal(marketAttemptReadback(attempt,snapshot([fixture()])),"same-unconfirmed");
  assert.deepEqual(attempt.request.payload.goal,{market_evidence_id:"e-1",market_opportunity_id:"o-1",market_review_revision:"r-1",constraints:[initial.action_hints.review_key]});
  assert.equal(attempt.key,key);
  assert.throws(()=>attempt.request.payload.goal.constraints[0]="changed",TypeError);
  assert.throws(()=>attempt.request.payload.user_id="other",TypeError);
});

for (const [label,row] of [
  ["review revision",fixture({market_review_revision:"r-2",review_key:"market:e-1:o-1:r-2:qualified:12:40"})],
  ["same revision CRM denominator",fixture({lead_count:41,review_key:"market:e-1:o-1:r-1:qualified:12:41"})],
  ["owner change",fixture({}, {actor_id:"owner-b"})],
  ["different evidence",fixture({market_evidence_id:"e-2"})],
  ["malformed receipt ids",fixture({}, {saved_hypothesis_ids:[null]})],
]) {
  test(label+" cannot satisfy frozen readback or carry selection",()=>{
    assert.equal(exactMarketSelection(attempt.identity,[row]),"");
    assert.equal(marketAttemptReadback(attempt,snapshot([row])),"changed");
    assert.equal(attempt.key,key);
  });
}

test("only exact scope and canonical receipt can confirm",()=>{
  assert.equal(marketAttemptReadback(attempt,snapshot([fixture({}, {saved_hypothesis_ids:["h-1"]})])),"confirmed");
  assert.equal(marketAttemptReadback(attempt,snapshot([fixture({}, {saved_hypothesis_ids:["h-1"]})],{business_id:"foreign"})),"unavailable");
  assert.equal(marketAttemptReadback(attempt,snapshot([])),"changed");
  assert.equal(marketAttemptReadback(attempt,undefined),"unavailable");
  assert.equal(marketAttemptReadback(attempt,snapshot([fixture(),fixture()])), "unavailable");
  assert.equal(exactMarketSelection(attempt.identity,[fixture(),fixture()]), "");
  assert.equal(marketAttemptReadback(attempt,snapshot([fixture()],{write_actions_enabled:true})),"unavailable");
  assert.throws(()=>marketAttempt({...scope,row:fixture({budget_minor:1}),key}));
});

test("UI uses explicit attempt identity before execution and exact readback",()=>{
  const text=readFileSync(new URL("../../frontend/src/AcquisitionPlanner.jsx",import.meta.url),"utf8");
  const component=text.slice(text.indexOf("function MarketObservations("),text.indexOf("const BUDGET_PERIODS"));
  assert.match(component,/setSelected\(previous => exactMarketSelection\(previous, result\.opportunities\)\)/);
  assert.match(component,/const outcome = await onExecute\(attempt\.request, attempt\.key\)/);
  assert.ok(component.indexOf("setPending(attempt)") < component.indexOf("const outcome = await onExecute"));
  assert.match(component,/marketAttemptReadback\(attempt, fresh\)/);
  assert.match(component,/next && pending && next !== pending\.identity/);
  assert.match(component,/value=\{marketObservationIdentity\(row\)\}/);
});
