// Canonical support consent projection only. These validators do not grant,
// revoke or infer authorization from a transport acknowledgement.
const reasons = new Set(["not_granted", "revoked", "case_changed", "expired", "active"]);
const integer = value => Number.isSafeInteger(value) && value >= 0;
const identifier = value => typeof value === "string" && value.trim().length > 0;
export function isSupportConsentState(value, caseId) {
  return identifier(caseId) && value?.case_id === caseId && typeof value.active === "boolean" &&
    reasons.has(value.reason) && value.active === (value.reason === "active") &&
    integer(value.fact_revision) && integer(value.views) && value.views<=value.fact_revision &&
    (value.reason === "not_granted"
      ? value.fact_revision===0 && value.grant_id === null && value.expires_at_ms === null
      : value.fact_revision>0 && identifier(value.grant_id) && integer(value.expires_at_ms));
}
export function isSupportConsentAudit(value, caseId) {
  return isSupportConsentState(value, caseId) && Array.isArray(value.entries) &&
    integer(value.total) && value.total === value.fact_revision &&
    value.entries.length === Math.min(100, value.total) && value.truncated === (value.total > 100) &&
    value.entries.every(row => integer(row?.at_ms) &&
      (row.action === "granted" && integer(row.expires_at_ms) && row.expires_at_ms > row.at_ms ||
       row.action === "revoked" && ["owner","operator"].includes(row.actor_role) ||
       row.action === "diagnostics_viewed"));
}
export function consentAuditAfterReceipt(audit, receipt) {
  // A newer projection is still truthful even when the grant changed since
  // the command. Do not equate that newer state with the past action outcome.
  if (!isSupportConsentState(receipt, receipt?.case_id) || !isSupportConsentAudit(audit, receipt.case_id) || audit.fact_revision < receipt.fact_revision) return false;
  return audit.fact_revision > receipt.fact_revision ||
    audit.grant_id === receipt.grant_id && (audit.active === receipt.active || receipt.active && !audit.active);
}
