import test from "node:test";
import assert from "node:assert/strict";
import {validateDiscoverySnapshot,ownerFactEditable,ownerFactQuestionAllowed,discoveryAttemptOutcome,discoveryAttemptSuperseded,sameDiscoveryValue} from "../../frontend/src/businessDiscoveryReview.mjs";
const field=(patch={})=>({key:"economics.margin_pct",field_path:"business.economics.margin_pct",value_kind:"percentage",status:"known",covered:true,owner_asserted:true,provider_observed:false,conflict:false,epistemic_status:"OWNER_ASSERTED",evidence_ids:["evidence"],observed_at_ms:20,value:41.5,...patch});
const snapshot=(row=field(),patch={})=>({tenant_id:"t",business_id:"b",schema_version:"business_discovery_workspace@v1",state_id:"state",fields:[row],progress:{total_fields:1,covered_fields:row.covered?1:0,remaining_fields:row.covered?0:1,complete:row.covered,owner_asserted_fields:row.owner_asserted?1:0,next_field_key:row.covered?null:row.key},assertion:{fact_id:"fact",evidence_id:"evidence",state_id:"state",field_path:row.field_path,replayed:true},...patch});
const attempt={fieldPath:"business.economics.margin_pct",body:{field_key:"economics.margin_pct",value:41.5,unknown:false,observed_at_ms:20}};
test("scope and schema/progress are exact and invalid responses rejected",()=>{
 assert.equal(validateDiscoverySnapshot(snapshot(),"t","b").state_id,"state");
 for(const bad of [{tenant_id:"other"},{business_id:"other"},{schema_version:"v0"},{progress:{total_fields:0}},{fields:[field(),field()]}]) assert.throws(()=>validateDiscoverySnapshot(snapshot(field(),bad),"t","b"));
});
test("owner known and unknown are editable; confirmed or conflicted evidence is not",()=>{
 assert.equal(ownerFactEditable(field()),true);
 assert.equal(ownerFactEditable(field({status:"unknown",value:null})),true);
 for(const patch of [{owner_asserted:false},{provider_observed:true},{conflict:true},{epistemic_status:"VERIFIED"},{epistemic_status:"CONFLICTED"}])assert.equal(ownerFactEditable(field(patch)),false);
 for(const patch of [{provider_observed:true},{conflict:true},{epistemic_status:"VERIFIED"}])assert.equal(ownerFactQuestionAllowed(field(patch)),false);
});
test("receipt cannot assert newest projection if state, evidence, time or value differs",()=>{
 assert.equal(discoveryAttemptOutcome(snapshot(),attempt),"current");
 for(const patch of [{value:49},{evidence_ids:["new"]},{observed_at_ms:21},{provider_observed:true}])assert.equal(discoveryAttemptOutcome(snapshot(field(patch)),attempt),"durable_not_current");
 assert.equal(discoveryAttemptOutcome(snapshot(field(),{state_id:"new"}),attempt),"durable_not_current");
 assert.throws(()=>discoveryAttemptOutcome(snapshot(field(),{assertion:{}}),attempt));
 assert.equal(discoveryAttemptOutcome(snapshot(field({status:"unknown",value:null})),{...attempt,body:{...attempt.body,unknown:true,value:null}}),"current");
});
test("GET is reconciliation only, conflicting later evidence blocks replay action",()=>{
 assert.equal(discoveryAttemptSuperseded(snapshot(),attempt),false);
 assert.equal(discoveryAttemptSuperseded(snapshot(field({value:49,observed_at_ms:21})),attempt),true);
 assert.equal(discoveryAttemptSuperseded(snapshot(field({value:40,observed_at_ms:19})),attempt),false);
 assert.equal(discoveryAttemptSuperseded(snapshot(field({provider_observed:true})),attempt),true);
 assert.equal(sameDiscoveryValue({amount_minor:0,currency:"EUR"},{currency:"EUR",amount_minor:0}),true);
 assert.equal(sameDiscoveryValue({amount_minor:0,currency:"EUR"},{currency:"RUB",amount_minor:0}),false);
});
