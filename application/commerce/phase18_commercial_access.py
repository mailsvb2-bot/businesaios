"""Paid program read-model over canonical Order, Billing and PSP checkout facts.

No entitlement table, second payment owner, or implicit delivery. A grant is
derived afresh at every enrollment/send/provider acceptance. Reversal evidence
must be supplied by a server-trusted authority; unknown means no access.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from urllib.parse import urlsplit

from application.commerce.phase18_commercial_order import (
    _KIND,
    COMMERCIAL_ORDER_KINDS,
    OFFERING_ORDER_KIND,
    _required,
    bound_fulfilment_receipt,
    bound_order_invoice,
    commercial_invoice_snapshot,
    read_commercial_order,
)
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE

CANON_PHASE18_PAID_PROGRAM_ACCESS_PROJECTION = True
_CHECKOUT_SOURCE = "phase18_commercial_checkout"
_CHECKOUT_FACT = "commercial.checkout_created"


@dataclass(frozen=True)
class CommercialCheckout:
    tenant_id: str
    business_id: str
    order_id: str
    invoice_id: str
    provider_name: str
    external_reference: str
    checkout_url: str
    amount_minor: int
    currency: str
    status: str = "awaiting_payment"


def read_saved_commercial_checkout(event_store, *, tenant_id: str, business_id: str, order_id: str) -> CommercialCheckout | None:
    matches = []
    for event in event_store.iter_events(
        tenant_id=tenant_id, start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE,
    ):
        if event.get("source") != _CHECKOUT_SOURCE:
            continue
        fact = event.get("payload") or {}
        if (fact.get("business_id") != business_id
                or fact.get("entity_id") != order_id):
            continue
        if fact.get("fact_type") != _CHECKOUT_FACT or not isinstance(fact.get("payload"), dict):
            raise RuntimeError("commercial_checkout_durable_fact_invalid")
        row = dict(fact["payload"])
        if (row.get("tenant_id") != tenant_id or row.get("business_id") != business_id
                or row.get("order_id") != order_id):
            raise RuntimeError("commercial_checkout_durable_scope_invalid")
        try:
            result = CommercialCheckout(**row)
        except TypeError as exc:
            raise RuntimeError("commercial_checkout_durable_payload_invalid") from exc
        if (result.status != "awaiting_payment" or result.amount_minor <= 0
                or not result.provider_name or not result.external_reference
                or not _secure_url(result.checkout_url)):
            raise RuntimeError("commercial_checkout_durable_payload_invalid")
        matches.append(result)
    if len(matches) > 1:
        raise RuntimeError("commercial_checkout_duplicate_durable_fact")
    return matches[0] if matches else None


def _secure_url(url: object) -> bool:
    if not isinstance(url, str) or len(url) > 4096:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (parsed.scheme == "https" and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None
            and not parsed.fragment and not any(ord(c) < 32 for c in url))



def _checkout_payment_proof(invoices, saved, *, tenant_id, business_id, order_id, invoice_id, amount_minor, currency, include_credited=True, require_live_merchant=False):
    if saved is None:
        return None
    if (saved.tenant_id, saved.business_id, saved.order_id, saved.invoice_id, saved.amount_minor, saved.currency) != (
            tenant_id, business_id, order_id, invoice_id, amount_minor, currency
    ) or not saved.provider_name or not saved.external_reference or saved.status != "awaiting_payment":
        raise RuntimeError("commercial_checkout_invoice_provenance_invalid")
    return invoices.verified_commercial_payment_proof(
        tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
        provider_name=saved.provider_name, external_reference=saved.external_reference, include_credited=include_credited, require_live_merchant=require_live_merchant)


def customer_order_page(purchases, checkout, paid_access, *, tenant_id, business_id, customer_id, page, size):
    """Read only purchases explicitly bound to the authenticated canonical customer."""
    scope = dict(tenant_id=tenant_id, business_id=business_id)
    matches = []
    for order in purchases.orders.list_for_business(**scope):
        if order.order_kind not in COMMERCIAL_ORDER_KINDS:
            continue
        order, link = purchases._read(**scope, order_id=order.order_id)
        if link["customer_id"] == customer_id:
            matches.append((order, link))
    pages = max(1, (len(matches) + size - 1) // size)
    if not 0 <= page < pages:
        raise ValueError("customer_order_page_invalid")
    rows = list(reversed(matches))
    result = []
    for order, link in rows[page*size:(page+1)*size]:
        invoice, summary = commercial_invoice_snapshot(purchases.invoices, order, link)
        _, verified, eligible, _, _ = commercial_payment_projection(
            invoices=purchases.invoices, checkouts=checkout, paid_access=paid_access, order=order, invoice=invoice)
        title = link["offering_title"] if order.order_kind == OFFERING_ORDER_KIND else purchases.programs.get(**scope, program_id=link["program_id"])["title"]
        result.append(dict(title=title, amount_minor=summary["amount_minor"], currency=summary["currency"],
                           invoice_status=summary["invoice_status"], order_status=order.lifecycle_status.value,
                           verified=verified, eligible=eligible,
                           **({"checkout_supported": False} if order.order_kind == OFFERING_ORDER_KIND else {})))
    return result, pages


def commercial_payment_projection(*, invoices, checkouts, paid_access, order, invoice):
    if invoice is None or invoice.status.value == "draft":
        return False, False, False, "invoice_recovery_required", None
    if order.order_kind == OFFERING_ORDER_KIND:
        return False, False, False, "offering_payment_and_fulfilment_authority_unconfigured", None
    scope = dict(tenant_id=order.tenant_id, business_id=order.business_id, order_id=order.order_id)
    saved = checkouts._saved(**scope) if checkouts is not None else None
    proof = _checkout_payment_proof(invoices, saved, **scope, invoice_id=invoice.invoice_id,
                                  amount_minor=invoice.total_minor, currency=invoice.currency)
    verified = proof is not None
    eligible, reason = False, "payment_authority_unconfigured" if paid_access is None else "psp_not_verified"
    if verified and paid_access is not None:
        try:
            ready = paid_access.order_readiness(**scope)
        except ValueError as exc:
            if str(exc) != "commercial_yookassa_live_merchant_required":
                raise
            return saved is not None, verified, False, str(exc), proof[1] if proof else None
        if (ready.order_id, ready.invoice_id) != (order.order_id, invoice.invoice_id):
            raise RuntimeError("commercial_order_payment_readiness_scope_mismatch")
        eligible, reason = ready.eligible is True and ready.invoice_paid is True and ready.external_payment_verified is True, ready.reason
    return saved is not None, verified, eligible, reason, proof[1] if proof else None


def historical_cost_binding(orders, invoices, programs, event_store, **scope):
    """Durable classification anchor only, not current PSP-reversal authority."""
    order, link = read_commercial_order(orders, **scope)
    if order.order_kind != _KIND or order.lifecycle_status.value != "fulfilled":
        return None
    invoice = bound_order_invoice(invoices, order, link)
    saved = read_saved_commercial_checkout(event_store, **scope)
    payment = _checkout_payment_proof(invoices, saved, **scope, invoice_id=invoice.invoice_id,
        amount_minor=invoice.total_minor, currency=invoice.currency, include_credited=False, require_live_merchant=True)
    receipt = link.get("fulfilment_evidence") or {}
    outcome = bound_fulfilment_receipt(programs, receipt, **scope, invoice_id=invoice.invoice_id,
        customer_id=link["customer_id"], program_id=link["program_id"]) if receipt.get("source") == "program_completion" else None
    return {**scope, "invoice_id":invoice.invoice_id, "program_id":link["program_id"], "capture_id":payment[0],
            "fulfilment_id":outcome, "amount_minor":invoice.total_minor, "currency":invoice.currency} if payment and outcome else None


def _conversion_export_projection(payload, *, ready, amount_minor, currency, origin):
    """Prepare internal evidence only; no provider identity or consent can be inferred."""
    from interfaces.ads.registry import CONNECTORS

    chain = payload["chain"]
    blockers = [f"missing_{key}" for key in ("interaction", "customer", "conversion", "payment", "outcome") if not chain[key]]
    if not ready.eligible:
        blockers.append("payment_not_currently_eligible")
    if not payload["verified"] and not blockers:
        blockers.append("outcome_not_verified")
    def fingerprint(parts):
        return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    key = None if blockers else fingerprint(("fulfilled_purchase_v1", payload["tenant_id"], payload["business_id"], chain["conversion"]))
    proof = None if key is None else fingerprint((key, chain["customer"], chain["interaction"], chain["payment"], chain["outcome"], origin["observed_at_ms"], amount_minor, currency))
    return {"status": "blocked", "sent": False, "missing": ["verified_provider_click_identity", "conversion_export_consent", "configured_conversion_export_destination"],
            "first_party_candidate": {"status": "blocked" if blockers else "verified_first_party", "kind": "fulfilled_purchase_v1",
                                      "dedup_key": key, "evidence_fingerprint": proof, "blockers": blockers},
            "consent": {"purpose": "advertising_conversion_export", "status": "authority_unavailable"},
            "provider_identity": {"status": "unverified"},
            "destination": {"status": "transport_contract_unavailable", "account_scope_verified": False,
                            "provider_contracts": [{"provider": name, "connector_status": row["status"], "conversion_export_supported": False}
                                                   for name, row in sorted(CONNECTORS.items())]}}


class CanonicalPaidProgramAccess:
    """CommercialProgramPurchaseService remains the single decision owner."""

    def __init__(
        self, *, purchases: Any, checkouts: Any, reversal_reader: Any,
    ) -> None:
        if not callable(reversal_reader):
            raise TypeError("commercial_reversal_authority_required")
        if not callable(getattr(checkouts, "_saved", None)):
            raise TypeError("commercial_durable_checkout_owner_required")
        if not all(callable(getattr(purchases.invoices, name, None)) for name in (
                "has_verified_commercial_settlement", "verified_commercial_payment_proof")):
            raise TypeError("commercial_invoice_evidence_owner_required")
        self._purchases = purchases
        self._checkouts = checkouts
        self._reversal_reader = reversal_reader

    def _verified_payment(
        self, *, tenant_id: str, business_id: str, order_id: str,
        invoice_id: str, amount_minor: int, currency: str,
    ) -> bool:
        scope = dict(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        return _checkout_payment_proof(self._purchases.invoices, self._checkouts._saved(**scope),
                                  **scope, invoice_id=invoice_id, amount_minor=amount_minor, currency=currency, include_credited=False) is not None

    def order_readiness(self, *, tenant_id: str, business_id: str, order_id: str):
        """Use the same payment and reversal authorities for every order consumer."""
        return self._purchases.execution_readiness(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            payment_evidence_reader=self._verified_payment,
            reversal_reader=self._reversal_reader,
        )

    def outcome_attribution(self, *, tenant_id: str, business_id: str, order_id: str, origin_reader=None) -> dict:
        from attribution.catalog import AttributionEngine
        scope = dict(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        order, link = self._purchases._read(**scope)
        saved = self._checkouts._saved(**scope)
        ready = self.order_readiness(**scope)
        payment_proof = _checkout_payment_proof(self._purchases.invoices, saved, **scope, invoice_id=ready.invoice_id,
                                               amount_minor=link["amount_minor"], currency=link["currency"], require_live_merchant=True)
        payment = payment_proof[0] if payment_proof else None
        receipt = link.get("fulfilment_evidence") or {}
        outcome = bound_fulfilment_receipt(
            self._purchases.programs, receipt, **scope, invoice_id=ready.invoice_id,
            customer_id=link["customer_id"], program_id=link["program_id"],
        ) if order.lifecycle_status.value == "fulfilled" and receipt.get("source") == "program_completion" else None
        origin = origin_reader(tenant_id=tenant_id, business_id=business_id, lead_id=link["lead_id"],
            customer_id=link["customer_id"], order_created_at_ms=order.created_at_ms) if origin_reader is not None else {
            "lead_id": link["lead_id"], "channel": None, "interaction_id": None, "observed_at_ms": None, "status": "authority_unavailable"}
        if origin["lead_id"] != link["lead_id"]:
            raise RuntimeError("commercial_origin_scope_mismatch")
        interaction = origin["interaction_id"] if origin["status"] == "verified_first_party" else None
        result = AttributionEngine().attribute_canonical({
            "tenant_id": tenant_id, "business_id": business_id, "customer_id": link["customer_id"],
            "conversion_id": order_id, "payment_id": payment, "outcome_id": outcome, "interaction_id": interaction,
            "verified": bool(payment and outcome and ready.eligible),
            "evidence_refs": tuple(x for x in (interaction, payment, outcome) if x),
        })
        return {**result, "payload": {**result["payload"], "current_payment_eligible": ready.eligible,
                "first_party_origin": origin, "financial_evidence": {
                    "currency": link["currency"], "verified_capture_minor": link["amount_minor"] if payment else None,
                    "current_eligible_minor": link["amount_minor"] if payment and ready.eligible else None,
                    "readiness_reason": ready.reason, "verified_acquisition_cost_minor": None, "profit_minor": None},
                "conversion_export": _conversion_export_projection(result["payload"], ready=ready,
                    amount_minor=link["amount_minor"], currency=link["currency"], origin=origin),
                "learning_eligible": False, "learning_blockers": [*result["payload"]["missing_chain"], "canonical_reward_binding_unavailable"]}}

    def _eligible_orders(self, *, tenant_id: str, business_id: str, program_id: str,
                         customer_id: str, active_only: bool = False):
        scope = {"tenant_id": _required("tenant_id", tenant_id), "business_id": _required("business_id", business_id)}
        program_id, customer_id = _required("program_id", program_id), _required("customer_id", customer_id)
        for order in self._purchases.orders.list_for_business(**scope):
            if order.order_kind == _KIND and (not active_only or order.lifecycle_status.value == "active") and self.require_bound_access(
                **scope, program_id=program_id, customer_id=customer_id, order_id=order.order_id):
                yield order.order_id

    def enrollment_order(self, *, tenant_id: str, business_id: str, program_id: str, customer_id: str) -> str:
        candidates = tuple(self._eligible_orders(tenant_id=tenant_id, business_id=business_id,
                                                program_id=program_id, customer_id=customer_id, active_only=True))
        if len(candidates) != 1:
            raise RuntimeError("commercial_enrollment_order_missing_or_ambiguous")
        return candidates[0]

    def require_bound_access(self, *, tenant_id: str, business_id: str,
                             program_id: str, customer_id: str, order_id: str) -> bool:
        """A different purchase must never revive a revoked enrollment."""
        if not isinstance(order_id, str) or not order_id:
            return False
        _, link = self._purchases._read(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        )
        if link.get("program_id") != program_id or link["customer_id"] != customer_id:
            return False
        return self.order_readiness(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        ).eligible

    def reconcile_program_completion(self, *, tenant_id: str, business_id: str,
                                     program_id: str, enrollment_id: str) -> bool:
        """Project the existing program owner's completed enrollment onto its bound order."""
        programs = self._purchases.programs
        scope = dict(tenant_id=tenant_id, business_id=business_id)
        enrollment_scope = dict(scope, program_id=program_id, enrollment_id=enrollment_id)
        enrollment = programs.get_enrollment(**enrollment_scope)
        order_id = enrollment.get("commercial_order_id")
        if not order_id:
            return False  # legacy enrollments have no proven order binding
        proof = programs.commercial_completion_evidence(**enrollment_scope)
        if proof is None:
            return False
        order_scope = dict(scope, order_id=order_id)
        order, link = self._purchases._read(**order_scope)
        if (link.get("program_id") != program_id or link["customer_id"] != enrollment["customer_id"]):
            raise RuntimeError("commercial_completion_order_binding_invalid")
        if not self.order_readiness(**order_scope).eligible:
            return False
        self._purchases.record_fulfilment(
            **order_scope, delivery_evidence={**order_scope, "invoice_id": link["invoice_id"],
                "customer_id": link["customer_id"], "program_id": program_id,
                "source": "program_completion", "receipt_id": proof["receipt_id"]},
            payment_evidence_reader=self._verified_payment, reversal_reader=self._reversal_reader,
            occurred_at_ms=max(order.updated_at_ms, proof["recorded_at_ms"]),
        )
        return True

    def require_access(self, *, tenant_id: str, business_id: str, program_id: str, customer_id: str) -> bool:
        return next(self._eligible_orders(tenant_id=tenant_id, business_id=business_id,
                                         program_id=program_id, customer_id=customer_id), None) is not None


__all__ = [
    "CANON_PHASE18_PAID_PROGRAM_ACCESS_PROJECTION", "CanonicalPaidProgramAccess",
]
