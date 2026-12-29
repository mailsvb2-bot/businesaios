// Display admission is separate from the canonical LeadRegistry write owner.
// An abbreviated history is never evidence that work has not been recorded.
export function readGrowthCompletion(advisory,history){
 const fp=advisory?.goal?.mature_qualification_fingerprint;
 const candidates=advisory?.hypothesis?.action_hints?.review_lead_ids;
 const value=history?.review_completion;
 if(!/^[a-f0-9]{64}$/.test(fp||"")||!Array.isArray(candidates)||candidates.length>20||
   candidates.some(id=>typeof id!=="string"||!id)||new Set(candidates).size!==candidates.length||
   !value||value.growth_review!==fp||!Array.isArray(value.completed_lead_ids)||!Array.isArray(value.blocked_lead_ids))return null;
 const completed=value.completed_lead_ids,blocked=value.blocked_lead_ids,all=[...completed,...blocked];
 if(new Set(all).size!==all.length||all.some(id=>!candidates.includes(id)))return null;
 if(!Array.isArray(history.rows)||history.rows.some(row=>row.growth_review===fp&&candidates.includes(row.lead_id)&&!completed.includes(row.lead_id)))return null;
 return {completed,blocked,available:candidates.filter(id=>!all.includes(id))};
}
