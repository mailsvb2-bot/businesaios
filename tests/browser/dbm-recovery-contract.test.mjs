import test from "node:test";
import assert from "node:assert/strict";
import {confirmDiscovery,confirmObservation,confirmBlueprint,confirmDecision,confirmMeasurement,confirmSuggestions} from "../../frontend/src/processJourneyEvidence.mjs";
const owner={tenantId:"t",businessId:"b"},scope={tenant_id:"t",business_id:"b"},op={opportunity_id:"opp",process_key:"followup",eligible:true,priority_score:20,confidence:.7,manual_minutes_per_30d:300,realized_loss_per_30d:null,revenue_at_risk_per_30d:null};
const body={owner_goal:"Goal",expected_coverage:.5};
const plan={...scope,blueprint:{blueprint_id:"bp",process_key:op.process_key,goal:"Goal",executable:false,initial_stage:"observe"},decisioncore_advisory:{business_id:"b",objective:"Goal",metadata:{source:"discover_build_measure",blueprint_id:"bp",opportunity_id:"opp",baseline_fingerprint:"a".repeat(64),process_key:op.process_key,requested_stage:"observe",executable:false,owner_workspace:true}},decisioncore_goal:"Goal",execution_created:false,approval_created:false,measurement_ready:false};
const decision={...scope,goal:"Goal",process_blueprint_id:"bp",process_baseline_fingerprint:"a".repeat(64),run_id:"run",trace_id:"trace",completed:false,stop_reason:"guarded",steps:[]};
test("readback scope is exact and cannot attach unrelated opportunity or duplicate IDs",()=>{
 assert.equal(confirmDiscovery({...scope,status:"ok",opportunities:[op],rejected:[]},owner).opportunities[0],op);
 for(const wrong of [{tenant_id:"other"},{opportunities:[op,op]},{opportunities:[{...op,eligible:false}]}])assert.throws(()=>confirmDiscovery({...scope,status:"ok",opportunities:[op],rejected:[],...wrong},owner));
 assert.deepEqual(confirmSuggestions({...scope,status:"no_confirmed_events",suggestions:[],writes:"owner_confirms_each"},owner),[]);
});
test("observation receipt binds exact process and actual timestamp, never a provider assertion",()=>{
 const data={process_key:"followup",occurred_at:"2026-01-01T00:00:00Z"};
 const receipt={...scope,...data,status:"recorded",evidence_id:"e",source:"owner_asserted"};
 assert.equal(confirmObservation(receipt,owner,data),receipt);
 for(const wrong of [{process_key:"other"},{occurred_at:"2026-01-02T00:00:00Z"},{source:"provider"},{business_id:"foreign"}])assert.throws(()=>confirmObservation({...receipt,...wrong},owner,data));
});
test("blueprint and decision must be server scoped with exact plan/baseline and no executable shortcut",()=>{
 assert.equal(confirmBlueprint(plan,owner,op,body),plan);
 assert.equal(confirmDecision(decision,owner,plan),decision);
 assert.throws(()=>confirmBlueprint({...plan,blueprint:{...plan.blueprint,executable:true}},owner,op,body));
 assert.throws(()=>confirmBlueprint({...plan,decisioncore_advisory:{...plan.decisioncore_advisory,metadata:{...plan.decisioncore_advisory.metadata,opportunity_id:"foreign"}}},owner,op,body));
 for(const wrong of [{process_blueprint_id:"other"},{process_baseline_fingerprint:"b".repeat(64)},{tenant_id:"other"},{goal:"Different"},{run_id:""}])assert.throws(()=>confirmDecision({...decision,...wrong},owner,plan));
});
test("measurement admits only exact noncausal server evidence and rejects incomplete or foreign ROI",()=>{
 const blocked={...scope,blueprint_id:"bp",status:"intervention_not_verified",measurement:null,measurement_ready:false};assert.equal(confirmMeasurement(blocked,owner,plan),blocked);
 assert.throws(()=>confirmMeasurement({...blocked,measurement_ready:true},owner,plan));
 const period={observations:5,manual_minutes_per_30d:300,realized_loss_per_30d:null,confidence:.7};
 const r={blueprint_id:"bp",process_key:"followup",intervention_id:"synthetic",causal_claim_allowed:false,evidence_grade:"measured",comparison_design:"before_after",
 manual_minutes_saved_per_30d:100,manual_time_improvement_ratio:.2,gross_savings_per_30d:null,intervention_cost_per_30d:null,net_benefit_per_30d:null,roi_ratio:null,
 baseline:period,after:period,comparison_period:{baseline_start:"2026-01-01",baseline_end:"2026-01-30",after_start:"2026-02-01",after_end:"2026-02-28"},
 measured_effect:{manual_minutes_saved_per_30d:100,net_benefit_per_30d:null},confidence:{score:.7,evidence_grade:"measured",comparison_design:"before_after"}};
 const valid={...scope,blueprint_id:"bp",status:"ok",measurement_ready:true,measurement:r};
 assert.equal(confirmMeasurement(valid,owner,plan),valid);
 for(const wrong of [{causal_claim_allowed:true},{process_key:"wrong"},{blueprint_id:"other"},{gross_savings_per_30d:{amount_minor:"1",currency:"RUB"}},{confidence:null}])assert.throws(()=>confirmMeasurement({...valid,measurement:{...r,...wrong}},owner,plan));
});
test("saved plans validate exact owner/baseline even when not current opportunities",()=>{
 const historical={...plan,blueprint:{...plan.blueprint,blueprint_id:"bp_"+"a".repeat(20)},decisioncore_advisory:{...plan.decisioncore_advisory,metadata:{...plan.decisioncore_advisory.metadata,blueprint_id:"bp_"+"a".repeat(20)}},decision_recorded:true};
 const read={...scope,status:"ok",opportunities:[],rejected:[],saved_blueprints:[historical]};
 assert.equal(confirmDiscovery(read,owner).saved_blueprints[0],historical);
 for(const row of [{...historical,business_id:"foreign"},{...historical,decision_recorded:"yes"},{...historical,blueprint:{...historical.blueprint,executable:true}}])assert.throws(()=>confirmDiscovery({...read,saved_blueprints:[row]},owner));
 assert.throws(()=>confirmDiscovery({...read,saved_blueprints:[historical,historical]},owner));
});
