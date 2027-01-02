const text=v=>typeof v==="string"&&v.length>0&&v.length<=200;
const hash=v=>typeof v==="string"&&/^[a-f0-9]{64}$/.test(v);
const scope=(v,t,b)=>v?.tenant_id===t&&v.business_id===b;
export function validateLearningCatalog(value,tenant,business){
  if(!scope(value,tenant,business)||!Array.isArray(value.experiments))return null;
  const rows=value.experiments;
  if(new Set(rows.map(r=>r?.experiment_id)).size!==rows.length||
    rows.some(r=>!r||![r.experiment_id,r.policy_id,r.subject_id].every(text)||typeof r.name!=="string"||!r.name.trim()||
      !Array.isArray(r.metrics)||!r.metrics.length||!r.metrics.every(text)||new Set(r.metrics).size!==r.metrics.length))return null;
  return rows;
}
const INSUFFICIENT=new Set(["scoped_experiment_required","experiment_evidence_unavailable","experiment_policy_scope_mismatch","invalid_experiment_statistics"]);
export function validateLearningReview(value,tenant,business,subject,expected=""){
  if(!scope(value,tenant,business)||!subject||value.policy_id!==subject.policy_id||value.subject_id!==subject.subject_id||
    value.experiment_id!==subject.experiment_id||value.metric_key!==subject.metric_key||
    value.advisory_only!==true||value.promotion_authorized!==false)return null;
  if(value.status==="insufficient_evidence"||value.status==="stale_evidence"){
    if(value.status==="stale_evidence"?(value.reason!=="experiment_evidence_changed"||!hash(expected)):!INSUFFICIENT.has(value.reason))return null;
    if(["result_id","evidence_fingerprint","uplift","p_value","proposal","control_exposures","treatment_exposures","control_conversions","treatment_conversions"].some(k=>Object.hasOwn(value,k)))return null;
    return value;
  }
  if(!["hold","review_candidate"].includes(value.status)||!text(value.result_id)||!hash(value.evidence_fingerprint)||
    expected&&value.evidence_fingerprint!==expected||
    value.policy_scope!=="business_advisory"||typeof value.versioned_policy!=="boolean"||
    value.deployment_block_reason!=="platform_policy_requires_platform_governance"||
    !conversionOutcome(value)||
    !Number.isFinite(value.uplift)||!Number.isFinite(value.p_value)||value.p_value<0||value.p_value>1||
    typeof value.significant!=="boolean"||!["low","medium","high","critical"].includes(value.risk_level)||
    !["hold","partial","full","block"].includes(value.rollout_decision)||!Array.isArray(value.reasons)||
    !value.reasons.every(x=>typeof x==="string"&&x.length<=500))return null;
  const p=value.proposal,candidate=value.status==="review_candidate";
  if(!p||p.policy_name!==subject.policy_id||p.evidence_result_id!==value.result_id||p.evidence_fingerprint!==value.evidence_fingerprint||
    p.confidence!==0||p.reason!==(candidate?"experiment_supports_review":"hold_for_review"))return null;
  if(candidate&&(!value.versioned_policy||!value.significant||value.uplift<=0||value.risk_level!=="low"||value.rollout_decision!=="full"))return null;
  return value;
}

// Rates are derived solely from the exact aggregate attached to the signed result.
// A zero control rate has no relative denominator, even if the evaluator emits a fallback score.
export function conversionOutcome(value){
  const c=value?.control_conversions,t=value?.treatment_conversions,ce=value?.control_exposures,te=value?.treatment_exposures;
  if(![ce,te].every(n=>Number.isSafeInteger(n)&&n>0)||![c,t].every((n,i)=>Number.isSafeInteger(n)&&n>=0&&n<=[ce,te][i]))return null;
  const control=c/ce,treatment=t/te,absolute=treatment-control;
  return {control,treatment,absolute,relative:control===0?null:absolute/control};
}
