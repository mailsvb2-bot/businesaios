import {test} from "node:test";
import assert from "node:assert/strict";
import {readGrowthCompletion} from "./matureGrowthReview.js";
const fp="a".repeat(64);
const advisory={goal:{mature_qualification_fingerprint:fp},hypothesis:{action_hints:{review_lead_ids:["old-completed","other-owner","fresh"]}}};
const history={limited:true,rows:Array.from({length:50},(_,i)=>({growth_review:"b".repeat(64),lead_id:String(i)})),
 review_completion:{growth_review:fp,completed_lead_ids:["old-completed"],blocked_lead_ids:["other-owner"]}};
test("completion outside bounded history prevents resurrecting owner actions",()=>{
 assert.deepEqual(readGrowthCompletion(advisory,history),{completed:["old-completed"],blocked:["other-owner"],available:["fresh"]});
});
test("stale, contradictory, incomplete, duplicate, foreign completion fails closed",()=>{
 for(const value of [
  {...history,review_completion:null},
  {...history,review_completion:{...history.review_completion,growth_review:"b".repeat(64)}},
  {...history,review_completion:{...history.review_completion,completed_lead_ids:["foreign"]}},
  {...history,review_completion:{...history.review_completion,blocked_lead_ids:["old-completed"]}},
  {...history,rows:[{growth_review:fp,lead_id:"fresh"}]}
 ]) assert.equal(readGrowthCompletion(advisory,value),null);
});
