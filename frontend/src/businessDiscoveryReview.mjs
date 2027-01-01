const nonempty = (value) => typeof value === "string" && value.trim().length > 0;
const validStatus = new Set(["missing", "unknown", "known", "conflict", "absent", "null", "stale", "not_observed"]);
export function validateDiscoverySnapshot(snapshot, tenantId, businessId) {
  if (!snapshot || snapshot.tenant_id !== tenantId || snapshot.business_id !== businessId ||
      snapshot.schema_version !== "business_discovery_workspace@v1" ||
      !(snapshot.state_id === null || nonempty(snapshot.state_id)) || !Array.isArray(snapshot.fields)) {
    throw Error("Сервер вернул факты другого бизнеса или неподдерживаемый ответ.");
  }
  const keys = new Set(), paths = new Set();
  for (const field of snapshot.fields) {
    if (!field || !nonempty(field.key) || keys.has(field.key) || !nonempty(field.field_path) || paths.has(field.field_path) ||
        !["text", "money_minor", "percentage", "client_presence"].includes(field.value_kind) ||
        !validStatus.has(field.status) || typeof field.covered !== "boolean" ||
        typeof field.owner_asserted !== "boolean" || typeof field.provider_observed !== "boolean" ||
        typeof field.conflict !== "boolean" || !Array.isArray(field.evidence_ids) ||
        !field.evidence_ids.every(nonempty) ||
        !(field.observed_at_ms === null || Number.isSafeInteger(field.observed_at_ms))) {
      throw Error("Не удалось подтвердить структуру фактов бизнеса.");
    }
    keys.add(field.key); paths.add(field.field_path);
  }
  const p = snapshot.progress, covered = snapshot.fields.filter(field => field.covered).length;
  if (!p || p.total_fields !== snapshot.fields.length || p.covered_fields !== covered ||
      p.remaining_fields !== snapshot.fields.length - covered || p.complete !== (covered === snapshot.fields.length) ||
      p.owner_asserted_fields !== snapshot.fields.filter(field => field.owner_asserted).length ||
      p.next_field_key !== (snapshot.fields.find(field => !field.covered)?.key ?? null)) {
    throw Error("Не удалось подтвердить прогресс знакомства с бизнесом.");
  }
  return snapshot;
}
export function ownerFactQuestionAllowed(field) {
  return !!field && field.provider_observed === false && field.conflict === false &&
    field.epistemic_status !== "VERIFIED" && field.epistemic_status !== "CONFLICTED";
}
export function ownerFactEditable(field) {
  return field?.owner_asserted === true && ownerFactQuestionAllowed(field);
}
export function sameDiscoveryValue(a,b) {
  if (a === b) return true;
  return !!a && !!b && typeof a === "object" && typeof b === "object" &&
    Object.keys(a).length === 2 && Object.keys(b).length === 2 &&
    a.amount_minor === b.amount_minor && a.currency === b.currency;
}
export function discoveryAttemptOutcome(snapshot, attempt) {
  const receipt = snapshot.assertion;
  if (!receipt || !nonempty(receipt.fact_id) || !nonempty(receipt.evidence_id) ||
      !nonempty(receipt.state_id) || receipt.field_path !== attempt.fieldPath ||
      typeof receipt.replayed !== "boolean") {
    throw Error("Сервер не подтвердил точную квитанцию запроса.");
  }
  const field = snapshot.fields.find(row => row.key === attempt.body.field_key && row.field_path === attempt.fieldPath);
  if (!field) throw Error("Сервер не подтвердил поле запроса.");
  return snapshot.state_id === receipt.state_id && ownerFactEditable(field) &&
    field.evidence_ids.includes(receipt.evidence_id) && field.observed_at_ms === attempt.body.observed_at_ms &&
    (attempt.body.unknown ? field.status === "unknown" && field.value === null :
      field.status === "known" && sameDiscoveryValue(field.value,attempt.body.value)) ? "current" : "durable_not_current";
}
export function discoveryAttemptSuperseded(snapshot, attempt) {
  const field = snapshot.fields.find(row => row.key === attempt.body.field_key && row.field_path === attempt.fieldPath);
  if (!field) return true;
  if (field.provider_observed || field.conflict || field.epistemic_status === "VERIFIED" || field.epistemic_status === "CONFLICTED") return true;
  return Number.isSafeInteger(field.observed_at_ms) && field.observed_at_ms >= attempt.body.observed_at_ms &&
    !(field.observed_at_ms === attempt.body.observed_at_ms && field.owner_asserted &&
      (attempt.body.unknown ? field.status === "unknown" && field.value === null : sameDiscoveryValue(field.value, attempt.body.value)));
}
