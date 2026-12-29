// Presentation contract for the existing billing reconciler, not a new ledger.
const amount = value => Number.isSafeInteger(value) && value >= 0;
const id = value => typeof value === "string" && value.length > 0;
const currency = value => typeof value === "string" && /^[A-Z]{3}$/.test(value);
const perInvoice = new Set(["commercial_paid_without_psp_proof", "commercial_psp_proof_without_full_payment"]);
const aggregate = "commercial_paid_vs_psp_verified", mixed = "commercial_mixed_currency";
export function reconcilePresentation(report, tenantId, businessId, orders) {
  if (!report || report.tenant_id !== tenantId || report.business_id !== businessId ||
      report.ledger_source !== "billing.invoice_registry" || typeof report.clean !== "boolean" ||
      !amount(report.invoices_checked) || !amount(report.psp_verified) || report.psp_verified > report.invoices_checked ||
      !Array.isArray(report.drifts) || !Array.isArray(report.incomplete_order_ids)) return null;
  const invoices = new Map(), orderIds = new Set();
  for (const order of orders) {
    if (!id(order.order_id) || !id(order.invoice_id) || orderIds.has(order.order_id)) return null;
    orderIds.add(order.order_id);
    // Ambiguous invoice ownership must not acquire a guessed currency.
    invoices.set(order.invoice_id, invoices.has(order.invoice_id) ? null : order);
  }
  if (report.invoices_checked > orders.length || new Set(report.incomplete_order_ids).size !== report.incomplete_order_ids.length ||
      report.incomplete_order_ids.some(x => !orderIds.has(x)) ||
      report.clean !== (!report.drifts.length && !report.incomplete_order_ids.length)) return null;
  const seen = new Set(), drifts = [];
  for (const d of report.drifts) {
    if (!d || !amount(d.expected_minor) || !amount(d.observed_minor) || !Number.isSafeInteger(d.delta_minor) ||
        d.delta_minor !== d.observed_minor - d.expected_minor || !["medium", "high"].includes(d.severity)) return null;
    const kind = d.drift_key;
    let boundCurrency = null, orderId = null, currencies = [];
    if (perInvoice.has(kind)) {
      const order = invoices.get(d.invoice_id);
      if (!order || (d.currency != null && (!currency(d.currency) || d.currency !== order.currency))) return null;
      boundCurrency = currency(order.currency) ? order.currency : null;
      orderId = order.order_id;
    } else if (kind === aggregate) {
      if (d.invoice_id != null || !d.delta_minor) return null;
      // Older compatible payloads lack an exact currency. Preserve diagnosis only.
      if (d.currency != null) {
        if (!currency(d.currency) || !orders.some(o => o.currency === d.currency)) return null;
        boundCurrency = d.currency;
      }
    } else if (kind === mixed) {
      if (d.invoice_id != null || d.currency != null) return null;
      if (d.currencies !== undefined && (!Array.isArray(d.currencies) || d.currencies.length < 2 ||
          new Set(d.currencies).size !== d.currencies.length || d.currencies.some(c => !currency(c) || !orders.some(o => o.currency === c)))) return null;
      currencies = d.currencies || [];
    } else return null;
    const key = JSON.stringify([kind, d.invoice_id || null, boundCurrency]);
    if (seen.has(key)) return null;
    seen.add(key);
    drifts.push({ key, kind, orderId, currency: boundCurrency, currencies,
      deltaMinor: boundCurrency && kind !== mixed ? d.delta_minor : null });
  }
  return { clean: report.clean, invoicesChecked: report.invoices_checked, verified: report.psp_verified,
    incompleteOrderIds: report.incomplete_order_ids, drifts };
}
