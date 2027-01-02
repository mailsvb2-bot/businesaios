import test from "node:test";
import assert from "node:assert/strict";
import {isSupportConsentState,isSupportConsentAudit,consentAuditAfterReceipt} from "../../frontend/src/supportConsentEvidence.js";
const receipt={case_id:"case-a",active:true,reason:"active",grant_id:"grant-a",expires_at_ms:2000,views:0,fact_revision:1};
const granted={action:"granted",at_ms:1000,expires_at_ms:2000};
const audit={...receipt,total:1,truncated:false,entries:[granted]};
test("only typed canonical support consent and bounded audit are admitted",()=>{
 assert.equal(isSupportConsentState(receipt,"case-a"),true);
 assert.equal(isSupportConsentAudit(audit,"case-a"),true);
 for(const row of [null,{...audit,case_id:"case-b"},{...audit,reason:"expired"},{...audit,grant_id:null},
  {...audit,fact_revision:0,total:0,entries:[]},{...audit,views:2},{...audit,total:2},{...audit,truncated:true},
  {...audit,entries:[{action:"granted",at_ms:2000,expires_at_ms:1000}]},{...audit,entries:[{action:"other",at_ms:1000}]}]){
  assert.equal(isSupportConsentAudit(row,"case-a"),false);
 }
 const empty={case_id:"case-a",active:false,reason:"not_granted",grant_id:null,expires_at_ms:null,views:0,fact_revision:0,total:0,truncated:false,entries:[]};
 assert.equal(isSupportConsentAudit(empty,"case-a"),true);
 const bounded={...audit,total:101,fact_revision:101,views:100,truncated:true,entries:Array.from({length:100},()=>({action:"diagnostics_viewed",at_ms:1500}))};
 assert.equal(isSupportConsentAudit(bounded,"case-a"),true);
});
test("readback cannot be older or contradict same-revision revocation; expiration and newer grants remain current observations",()=>{
 assert.equal(consentAuditAfterReceipt(audit,receipt),true);
 assert.equal(consentAuditAfterReceipt({...audit,grant_id:"other"},receipt),false);
 assert.equal(consentAuditAfterReceipt({...audit,active:false,reason:"expired"},receipt),true);
 const revoked={...audit,active:false,reason:"revoked",fact_revision:2,total:2,entries:[granted,{action:"revoked",at_ms:1500,actor_role:"owner"}]};
 assert.equal(consentAuditAfterReceipt(revoked,receipt),true);
 assert.equal(consentAuditAfterReceipt(audit,revoked),false);
 assert.equal(consentAuditAfterReceipt({...revoked,active:true,reason:"active"},revoked),false);
 const newer={...revoked,active:true,reason:"active",grant_id:"grant-b",fact_revision:3,total:3,expires_at_ms:3000,entries:[...revoked.entries,{action:"granted",at_ms:2000,expires_at_ms:3000}]};
 assert.equal(consentAuditAfterReceipt(newer,revoked),true);
});
