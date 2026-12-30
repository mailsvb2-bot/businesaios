const nonempty = value => typeof value === "string" && value.trim().length > 0;
const receipts = values => Array.isArray(values) && values.every(nonempty) && new Set(values).size === values.length;
const valid = row => {
  const hints = row?.action_hints;
  return Boolean(hints && nonempty(row.actor_id) && receipts(row.saved_hypothesis_ids) &&
    hints.advisory_only === true && hints.budget_minor === 0 && hints.external_writes === false &&
    hints.buyer_demand_verified === false && hints.scope === "BUSINESS" &&
    [hints.market_opportunity_id, hints.market_review_revision, hints.market_evidence_id,
      hints.review_key, hints.market_source_url, hints.loss_stage].every(nonempty) &&
    Number.isSafeInteger(hints.loss_count) && Number.isSafeInteger(hints.lead_count) &&
    hints.loss_count >= 0 && hints.lead_count > 0 && hints.loss_count <= hints.lead_count);
};
export function marketObservationIdentity(row) {
  if (!valid(row)) return "";
  const h = row.action_hints;
  return JSON.stringify([row.actor_id,h.market_opportunity_id,h.market_review_revision,
    h.market_evidence_id,h.review_key,h.market_source_url,h.loss_stage,h.loss_count,h.lead_count]);
}
export function exactMarketSelection(identity, rows) {
  if (!nonempty(identity) || !Array.isArray(rows)) return "";
  return rows.filter(row => marketObservationIdentity(row) === identity).length === 1 ? identity : "";
}
export function marketAttempt({tenantId, businessId, row, key}) {
  const identity = marketObservationIdentity(row);
  if (!identity || !nonempty(tenantId) || !nonempty(businessId) || typeof key !== "string" ||
      !/^market-funnel-[a-f0-9]{64}$/.test(key) || row.saved_hypothesis_ids.length) throw Error("invalid_market_intent");
  const h = row.action_hints;
  const goal = Object.freeze({market_evidence_id:h.market_evidence_id, market_opportunity_id:h.market_opportunity_id,
    market_review_revision:h.market_review_revision, constraints:Object.freeze([h.review_key])});
  const payload = Object.freeze({tenant_id:tenantId, business_id:businessId, user_id:row.actor_id, channel:"web", goal});
  const request = Object.freeze({action_type:"growth_strategy_generate@v1", payload});
  return Object.freeze({tenantId,businessId,identity,request,key});
}
export function marketAttemptReadback(attempt, snapshot) {
  if (!attempt || !snapshot || snapshot.tenant_id !== attempt.tenantId || snapshot.business_id !== attempt.businessId ||
      snapshot.buyer_demand_verified !== false || snapshot.write_actions_enabled !== false ||
      !Array.isArray(snapshot.opportunities)) return "unavailable";
  const matches = snapshot.opportunities.filter(row => marketObservationIdentity(row) === attempt.identity);
  if (matches.length > 1) return "unavailable";
  if (!matches.length) return "changed";
  return matches[0].saved_hypothesis_ids.length ? "confirmed" : "same-unconfirmed";
}
