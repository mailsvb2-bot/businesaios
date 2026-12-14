"""Paid program read-model over canonical Order, Billing and PSP checkout facts.

No entitlement table, second payment owner, or implicit delivery. A grant is
derived afresh at every enrollment/send/provider acceptance. Reversal evidence
must be supplied by a server-trusted authority; unknown means no access.
"""
from __future__ import annotations

from typing import Any

from application.commerce.phase18_commercial_order import _KIND, _required

CANON_PHASE18_PAID_PROGRAM_ACCESS_PROJECTION = True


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
        checkout = self._checkouts._saved(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        )
        if checkout is None:
            return False
        if (
            checkout.tenant_id != tenant_id or checkout.business_id != business_id
            or checkout.order_id != order_id or checkout.invoice_id != invoice_id
            or checkout.amount_minor != amount_minor or checkout.currency != currency
            or not checkout.provider_name or not checkout.external_reference
            or checkout.status != "awaiting_payment"
        ):
            raise RuntimeError("commercial_access_checkout_provenance_invalid")
        return self._purchases.invoices.has_verified_commercial_settlement(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            provider_name=checkout.provider_name,
            external_reference=checkout.external_reference,
        )

    def order_readiness(self, *, tenant_id: str, business_id: str, order_id: str):
        """Use the same payment and reversal authorities for every order consumer."""
        return self._purchases.execution_readiness(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            payment_evidence_reader=self._verified_payment,
            reversal_reader=self._reversal_reader,
        )

    def enrollment_order(self, *, tenant_id: str, business_id: str,
                         program_id: str, customer_id: str) -> str:
        """Bind a new paid enrollment to exactly one eligible canonical order."""
        candidates = []
        for order in self._purchases.orders.list_for_business(
            tenant_id=tenant_id, business_id=business_id,
        ):
            if order.order_kind != _KIND:
                continue
            current, link = self._purchases._read(
                tenant_id=tenant_id, business_id=business_id, order_id=order.order_id,
            )
            if (link["program_id"] == program_id and link["customer_id"] == customer_id
                    and current.lifecycle_status.value == "active"
                    and self.order_readiness(tenant_id=tenant_id, business_id=business_id,
                                             order_id=order.order_id).eligible):
                candidates.append(order.order_id)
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
        enrollment = programs.get_enrollment(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
            enrollment_id=enrollment_id,
        )
        order_id = enrollment.get("commercial_order_id")
        if not order_id:
            return False  # legacy enrollments have no proven order binding
        proof = programs.commercial_completion_evidence(
            tenant_id=tenant_id, business_id=business_id, program_id=program_id,
            enrollment_id=enrollment_id,
        )
        if proof is None:
            return False
        order, link = self._purchases._read(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        )
        if (link["program_id"] != program_id or link["customer_id"] != enrollment["customer_id"]):
            raise RuntimeError("commercial_completion_order_binding_invalid")
        if not self.order_readiness(tenant_id=tenant_id, business_id=business_id,
                                    order_id=order_id).eligible:
            return False
        self._purchases.record_fulfilment(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
            delivery_evidence={"tenant_id": tenant_id, "business_id": business_id,
                               "order_id": order_id, "invoice_id": link["invoice_id"],
                               "customer_id": link["customer_id"], "program_id": program_id,
                               "source": "program_completion", "receipt_id": proof["receipt_id"]},
            payment_evidence_reader=self._verified_payment,
            reversal_reader=self._reversal_reader,
            occurred_at_ms=max(order.updated_at_ms, proof["recorded_at_ms"]),
        )
        return True

    def require_access(
        self, *, tenant_id: str, business_id: str,
        program_id: str, customer_id: str,
    ) -> bool:
        """Conservative, fresh scoped projection; never persists a separate grant.

        The app owner can call this on every paid enrollment or lesson
        execution. Return exactly True only for an existing active order,
        full immutable PSP settlement and a non-reversed payment verified by
        the existing server-owned reversal authority.
        """
        tenant_id = _required("tenant_id", tenant_id)
        business_id = _required("business_id", business_id)
        program_id = _required("program_id", program_id)
        customer_id = _required("customer_id", customer_id)
        for order in self._purchases.orders.list_for_business(
            tenant_id=tenant_id, business_id=business_id,
        ):
            if order.order_kind != _KIND:
                continue
            current, link = self._purchases._read(
                tenant_id=tenant_id, business_id=business_id,
                order_id=order.order_id,
            )
            if link["program_id"] != program_id or link["customer_id"] != customer_id:
                continue
            ready = self.order_readiness(
                tenant_id=tenant_id, business_id=business_id, order_id=current.order_id,
            )
            if ready.eligible:
                return True
        return False


__all__ = [
    "CANON_PHASE18_PAID_PROGRAM_ACCESS_PROJECTION", "CanonicalPaidProgramAccess",
]
