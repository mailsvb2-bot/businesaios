"""Paid program read-model over canonical Order, Billing and PSP checkout facts.

No entitlement table, second payment owner, or implicit delivery. A grant is
derived afresh at every enrollment/send/provider acceptance. Reversal evidence
must be supplied by a server-trusted authority; unknown means no access.
"""
from __future__ import annotations

from typing import Any

from application.commerce.phase18_commercial_order import _KIND, _required

CANON_PHASE18_PAID_PROGRAM_ACCESS_PROJECTION = True


def _checkout_verified(invoices, saved, *, tenant_id, business_id, order_id, invoice_id, amount_minor, currency):
    if saved is None:
        return False
    if (saved.tenant_id, saved.business_id, saved.order_id, saved.invoice_id, saved.amount_minor, saved.currency) != (
            tenant_id, business_id, order_id, invoice_id, amount_minor, currency
    ) or not saved.provider_name or not saved.external_reference or saved.status != "awaiting_payment":
        raise RuntimeError("commercial_checkout_invoice_provenance_invalid")
    return invoices.has_verified_commercial_settlement(
        tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
        provider_name=saved.provider_name, external_reference=saved.external_reference)


def commercial_payment_projection(*, invoices, checkouts, paid_access, order, invoice):
    scope = dict(tenant_id=order.tenant_id, business_id=order.business_id, order_id=order.order_id)
    saved = checkouts._saved(**scope) if checkouts is not None else None
    verified = _checkout_verified(invoices, saved, **scope, invoice_id=invoice.invoice_id,
                                  amount_minor=invoice.total_minor, currency=invoice.currency)
    eligible, reason = False, "payment_authority_unconfigured" if paid_access is None else "psp_not_verified"
    if verified and paid_access is not None:
        ready = paid_access.order_readiness(**scope)
        if (ready.order_id, ready.invoice_id) != (order.order_id, invoice.invoice_id):
            raise RuntimeError("commercial_order_payment_readiness_scope_mismatch")
        eligible, reason = ready.eligible is True and ready.invoice_paid is True and ready.external_payment_verified is True, ready.reason
    return saved is not None, verified, eligible, reason


class CanonicalPaidProgramAccess:
    """CommercialProgramPurchaseService remains the single decision owner."""

    def __init__(
        self, *, purchases: Any, checkouts: Any, reversal_reader: Any,
    ) -> None:
        if not callable(reversal_reader):
            raise TypeError("commercial_reversal_authority_required")
        if not callable(getattr(checkouts, "_saved", None)):
            raise TypeError("commercial_durable_checkout_owner_required")
        if not callable(getattr(purchases.invoices, "has_verified_commercial_settlement", None)):
            raise TypeError("commercial_invoice_evidence_owner_required")
        self._purchases = purchases
        self._checkouts = checkouts
        self._reversal_reader = reversal_reader

    def _verified_payment(
        self, *, tenant_id: str, business_id: str, order_id: str,
        invoice_id: str, amount_minor: int, currency: str,
    ) -> bool:
        scope = dict(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        return _checkout_verified(self._purchases.invoices, self._checkouts._saved(**scope),
                                  **scope, invoice_id=invoice_id, amount_minor=amount_minor, currency=currency)

    def order_readiness(self, *, tenant_id: str, business_id: str, order_id: str):
        """Use the same payment and reversal authorities for every order consumer."""
        return self._purchases.execution_readiness(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            payment_evidence_reader=self._verified_payment,
            reversal_reader=self._reversal_reader,
        )

    def outcome_attribution(self, *, tenant_id: str, business_id: str, order_id: str) -> dict:
        from attribution.catalog import AttributionEngine
        scope = dict(tenant_id=tenant_id, business_id=business_id, order_id=order_id)
        order, link = self._purchases._read(**scope)
        saved = self._checkouts._saved(**scope)
        ready = self.order_readiness(**scope)
        payment = self._purchases.invoices.verified_commercial_payment_id(
            tenant_id=tenant_id, business_id=business_id, invoice_id=ready.invoice_id,
            provider_name=saved.provider_name, external_reference=saved.external_reference,
        ) if saved is not None and ready.external_payment_verified else None
        receipt = link.get("fulfilment_evidence") or {}
        binding = dict(**scope, invoice_id=ready.invoice_id, customer_id=link["customer_id"], program_id=link["program_id"])
        outcome = None
        if (order.lifecycle_status.value == "fulfilled" and receipt.get("source") == "program_completion"
                and all(receipt.get(key) == value for key, value in binding.items())):
            enrollment_scope = dict(tenant_id=tenant_id, business_id=business_id, program_id=link["program_id"], enrollment_id=receipt["receipt_id"])
            try:
                enrollment = self._purchases.programs.get_enrollment(**enrollment_scope)
                if enrollment.get("commercial_order_id") == order_id and enrollment["customer_id"] == link["customer_id"]:
                    outcome = (self._purchases.programs.commercial_completion_evidence(**enrollment_scope) or {}).get("receipt_id")
            except KeyError as exc:
                if exc.args != ("program_enrollment_not_found",):
                    raise
        result = AttributionEngine().attribute_canonical({
            "tenant_id": tenant_id, "business_id": business_id, "customer_id": link["customer_id"],
            "conversion_id": order_id, "payment_id": payment, "outcome_id": outcome,
            "verified": bool(payment and outcome and ready.eligible),
            "evidence_refs": tuple(x for x in (payment, outcome) if x),
        })
        return {**result, "payload": {**result["payload"], "current_payment_eligible": ready.eligible,
                "learning_eligible": False, "learning_blockers": [*result["payload"]["missing_chain"], "canonical_reward_binding_unavailable"]}}

    def _eligible_orders(self, *, tenant_id: str, business_id: str, program_id: str,
                         customer_id: str, active_only: bool = False):
        scope = {"tenant_id": _required("tenant_id", tenant_id), "business_id": _required("business_id", business_id)}
        program_id, customer_id = _required("program_id", program_id), _required("customer_id", customer_id)
        for order in self._purchases.orders.list_for_business(**scope):
            if order.order_kind != _KIND or (active_only and order.lifecycle_status.value != "active"):
                continue
            if self.require_bound_access(**scope, program_id=program_id, customer_id=customer_id, order_id=order.order_id):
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
        if link["program_id"] != program_id or link["customer_id"] != customer_id:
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
        if (link["program_id"] != program_id or link["customer_id"] != enrollment["customer_id"]):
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
