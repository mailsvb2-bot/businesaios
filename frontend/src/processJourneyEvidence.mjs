const nonempty = value => typeof value === "string" && value.trim().length > 0;
const hex = value => typeof value === "string" && /^[a-f0-9]{64}$/i.test(value);
const finite = value => typeof value === "number" && Number.isFinite(value);
const nullableMetric = value => value === null || finite(value);
const money = value => value === null || (!!value && Number.isSafeInteger(value.amount_minor) && /^[A-Z]{3}$/.test(value.currency));
const scope = (value, owner) => !!value && nonempty(owner.tenantId) && nonempty(owner.businessId) &&
  value.tenant_id === owner.tenantId && value.business_id === owner.businessId;
const requireEvidence = (condition) => {if (!condition) throw Error("process_evidence_unconfirmed");};
const grade = new Set(["insufficient","directional","measured","controlled"]), design = new Set(["before_after","matched_control","holdout","randomized"]);
export function confirmDiscovery(value,owner) {
  requireEvidence(scope(value,owner) && ["ok","insufficient_process_evidence"].includes(value.status) &&
    Array.isArray(value.opportunities) && Array.isArray(value.rejected) && (value.status==="ok" || value.opportunities.length===0));
  const ids=new Set();
  for(const item of value.opportunities) {
    requireEvidence(nonempty(item.opportunity_id) && !ids.has(item.opportunity_id) && nonempty(item.process_key) &&
      item.eligible===true && finite(item.priority_score) && finite(item.confidence) && nullableMetric(item.manual_minutes_per_30d) &&
      money(item.realized_loss_per_30d) && money(item.revenue_at_risk_per_30d));
    ids.add(item.opportunity_id);
  }
  if(value.saved_blueprints!==undefined){
    requireEvidence(Array.isArray(value.saved_blueprints));
    const savedIds=new Set();
    for(const plan of value.saved_blueprints){
      confirmSavedBlueprint(plan,owner);
      requireEvidence(!savedIds.has(plan.blueprint.blueprint_id));savedIds.add(plan.blueprint.blueprint_id);
    }
  }
  return value;
}
export function confirmObservation(value,owner,body) {
  requireEvidence(scope(value,owner) && value.status==="recorded" && nonempty(value.evidence_id) &&
    value.process_key===body.process_key && Number.isFinite(Date.parse(value.occurred_at)) &&
    Date.parse(value.occurred_at)===Date.parse(body.occurred_at) && value.source==="owner_asserted");
  return value;
}
export function confirmBlueprint(value,owner,opportunity,body) {
  const b=value?.blueprint,ad=value?.decisioncore_advisory,m=ad?.metadata;
  requireEvidence(scope(value,owner) && nonempty(b?.blueprint_id) && b.process_key===opportunity.process_key &&
    b.goal===body.owner_goal && b.executable===false && nonempty(b.initial_stage) &&
    ad?.business_id===owner.businessId && nonempty(ad.objective) && value.decisioncore_goal===ad.objective &&
    m?.source==="discover_build_measure" && m.blueprint_id===b.blueprint_id &&
    m.opportunity_id===opportunity.opportunity_id && m.process_key===b.process_key &&
    hex(m.baseline_fingerprint) && m.requested_stage===b.initial_stage && m.executable===false && m.owner_workspace===true &&
    value.execution_created===false && value.approval_created===false && value.measurement_ready===false);
  return value;
}
export function confirmSavedBlueprint(value,owner) {
  const b=value?.blueprint, m=value?.decisioncore_advisory?.metadata;
  requireEvidence(nonempty(b?.process_key) && nonempty(b?.goal) && nonempty(m?.opportunity_id) &&
    /^bp_[a-f0-9]{20}$/.test(b?.blueprint_id||"") && [true,false,null].includes(value?.decision_recorded));
  return confirmBlueprint(value,owner,{process_key:b.process_key,opportunity_id:m.opportunity_id},{owner_goal:b.goal});
}
export function confirmDecision(value,owner,plan) {
  requireEvidence(scope(value,owner) && value.process_blueprint_id===plan?.blueprint?.blueprint_id &&
    value.process_baseline_fingerprint===plan?.decisioncore_advisory?.metadata?.baseline_fingerprint &&
    value.goal===plan.decisioncore_goal && nonempty(value.run_id) && nonempty(value.trace_id) &&
    typeof value.completed==="boolean" && typeof value.stop_reason==="string" && Array.isArray(value.steps));
  return value;
}
export function confirmMeasurement(value,owner,plan) {
  requireEvidence(scope(value,owner) && value.blueprint_id===plan?.blueprint?.blueprint_id);
  if(["intervention_not_verified","insufficient_after_evidence"].includes(value.status)) {
    requireEvidence(value.measurement===null && value.measurement_ready===false);return value;
  }
  const r=value.measurement;
  requireEvidence(value.status==="ok" && value.measurement_ready===true && r?.blueprint_id===value.blueprint_id &&
    r.process_key===plan.blueprint.process_key && nonempty(r.intervention_id) && r.causal_claim_allowed===false &&
    grade.has(r.evidence_grade) && design.has(r.comparison_design) &&
    nullableMetric(r.manual_minutes_saved_per_30d) && nullableMetric(r.manual_time_improvement_ratio) &&
    money(r.gross_savings_per_30d) && money(r.intervention_cost_per_30d) && money(r.net_benefit_per_30d) && nullableMetric(r.roi_ratio));
  for (const period of [r.baseline,r.after]) requireEvidence(period && Number.isSafeInteger(period.observations) &&
    nullableMetric(period.manual_minutes_per_30d) && money(period.realized_loss_per_30d) && finite(period.confidence));
  requireEvidence(r.comparison_period && ["baseline_start","baseline_end","after_start","after_end"].every(key=>Number.isFinite(Date.parse(r.comparison_period[key]))) &&
    r.measured_effect && nullableMetric(r.measured_effect.manual_minutes_saved_per_30d) && money(r.measured_effect.net_benefit_per_30d) &&
    r.confidence && grade.has(r.confidence.evidence_grade) && design.has(r.confidence.comparison_design) && finite(r.confidence.score));
  return value;
}
export function confirmSuggestions(value,owner) {
  requireEvidence(scope(value,owner) && ["ok","no_confirmed_events"].includes(value.status) && value.writes==="owner_confirms_each" && Array.isArray(value.suggestions));
  return value.suggestions;
}
