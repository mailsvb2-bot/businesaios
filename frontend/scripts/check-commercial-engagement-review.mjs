import assert from "node:assert/strict";
import {validatedEngagementReview as validate} from "../src/commercialEngagementReview.js";
const context={tenant_id:"t",business_id:"b",lead_id:"l",context_fingerprint:"c"};
const valid={...context,followup_queued:false,message_sent:false,operator_handoff_persisted:false,manual_approval_required:true,followup_candidate:false,outreach_suppressed:true,suppression_reason:"operator_review_required",handoff_reason:"explicit_human_request",handoff_priority:"high",handoff:{run_id:"sales:t:b:l",decision_id:"c",action:"commercial_sales_review",handoff_state:"awaiting_operator",operator_required:true,approval_required:true,handoff_reason:"explicit_human_request"}};
assert.equal(validate(valid,context,{}),valid);
const optout={...valid,suppression_reason:"customer_opt_out",handoff:null};
assert.equal(validate(optout,context,{customer_opted_out:true}),optout);
for(const patch of [
  {tenant_id:"other"},{business_id:"other"},{lead_id:"other"},{context_fingerprint:"other"},
  {message_sent:true},{followup_queued:true},{operator_handoff_persisted:true},{manual_approval_required:false},
  {followup_candidate:true},{outreach_suppressed:false},{suppression_reason:"unknown"},{handoff_reason:"unknown"},
  {handoff_priority:"critical"},{handoff:null},{handoff:{...valid.handoff,decision_id:"other"}},
  {handoff:{...valid.handoff,approval_required:false}},{handoff:{...valid.handoff,handoff_state:"resolved"}},
])assert.equal(validate({...valid,...patch},context,{}),null);
assert.equal(validate(valid,context,{customer_opted_out:true}),null);
assert.equal(validate(optout,context,{}),null);
assert.equal(validate({...optout,handoff:valid.handoff},context,{customer_opted_out:true}),null);
console.log("COMMERCIAL_ENGAGEMENT_REVIEW_CONTRACT_OK cases=22");
