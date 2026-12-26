"""Canonical Billing reconciliation of one externally verified commercial payment.

This module is NOT a second payment registry. Its only financial mutation
calls InvoiceRegistry.record_payment with a durable PSP evidence reference.
It must be called by server-trusted PSP verification, never by a browser,
the raw webhook payload, a chat message, or a model's assertion of payment.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from billing.commercial_cycle_contract import InvoiceLifecycleStatus
from billing.payment_provider_contract import PaymentCheckoutRequest, PaymentCheckoutSession
from shared.types import utc_now_iso

CANON_PHASE18_COMMERCIAL_SETTLEMENT = True


@dataclass(frozen=True)
class ProviderSettlementEvidence:
    provider_name: str
    merchant_id: str
    external_reference: str
    order_id: str
    invoice_id: str
    tenant_id: str
    business_id: str
    currency: str
    amount_minor: int
    status: str
    evidence_id: str
    live_merchant_verified: bool = False
    verified_refunded_minor: int | None = None
    refund_evidence_ids: tuple[str, ...] = ()
    refund_observed_at: str | None = None
    refund_observation_status: str = "refund_authority_unconfigured"


@dataclass(frozen=True)
class CommercialSettlementOutcome:
    order_id: str
    invoice_id: str
    billing_status: str
    paid_minor: int
    total_minor: int
    provider_verified: bool
    evidence_id: str | None
    provider_status: str = "unknown"
    verified_refunded_minor: int | None = None
    verified_net_minor: int | None = None
    refund_evidence_ids: tuple[str, ...] = ()
    refund_observed_at: str | None = None
    refund_observation_status: str = "refund_authority_unconfigured"


class CommercialSettlementReconciler:
    """Only injected server-owned payment authority may provide evidence."""

    def __init__(self, *, purchases: Any, checkouts: Any, payment_verifier: Any,
                 configured_merchant_id: str | Mapping[str, str]) -> None:
        if isinstance(configured_merchant_id, Mapping):
            merchants = dict(configured_merchant_id)
            if (not merchants or any(
                not isinstance(name, str) or not name.strip()
                or not isinstance(merchant, str) or not merchant.strip()
                for name, merchant in merchants.items()
            )):
                raise ValueError("commercial_settlement_merchant_configuration_required")
        else:
            merchant = str(configured_merchant_id or "").strip()
            if not merchant:
                raise ValueError("commercial_settlement_merchant_configuration_required")
            merchants = {"*": merchant}
        if not callable(getattr(payment_verifier, "fetch_settlement_evidence", None)):
            raise TypeError("commercial_settlement_authoritative_provider_required")
        self._purchases = purchases
        self._checkouts = checkouts
        self._verifier = payment_verifier
        self._merchant_ids = merchants

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def reconcile(self, *, tenant_id: str, business_id: str,
                  order_id: str, scope_check: Callable[[], object] = lambda: None) -> CommercialSettlementOutcome:
        order, link = self._purchases._read(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        )
        if order.order_kind == "commercial_offering":
            raise ValueError("offering_payment_authority_unconfigured")
        session = self._checkouts._saved(
            tenant_id=tenant_id, business_id=business_id, order_id=order_id,
        )
        if session is None:
            raise LookupError("commercial_settlement_checkout_missing")
        invoice = self._purchases.bound_invoice(order, link, error="commercial_settlement_checkout_invoice_provenance_invalid")
        if (session.tenant_id != tenant_id or session.business_id != business_id
                or session.order_id != order_id or session.invoice_id != invoice.invoice_id
                or session.currency != invoice.currency or session.amount_minor != invoice.total_minor):
            raise RuntimeError("commercial_settlement_checkout_invoice_provenance_invalid")
        proof = self._verifier.fetch_settlement_evidence(
            tenant_id=tenant_id, business_id=business_id,
            provider_name=session.provider_name,
            external_reference=session.external_reference,
        )
        if type(proof) is not ProviderSettlementEvidence:
            raise RuntimeError("commercial_settlement_authoritative_evidence_invalid")
        expected_merchant = self._merchant_ids.get(session.provider_name)
        if expected_merchant is None:
            expected_merchant = self._merchant_ids.get("*")
        if not expected_merchant:
            raise RuntimeError("commercial_settlement_provider_not_authorized")
        expected = (
            session.provider_name, expected_merchant, session.external_reference,
            order_id, invoice.invoice_id, tenant_id, business_id, invoice.currency,
            invoice.total_minor,
        )
        received = (
            proof.provider_name, proof.merchant_id, proof.external_reference,
            proof.order_id, proof.invoice_id, proof.tenant_id, proof.business_id,
            proof.currency, proof.amount_minor,
        )
        if (received != expected or (proof.provider_name == "yookassa" and proof.live_merchant_verified is not True)
                or type(proof.amount_minor) is not int
                or proof.amount_minor <= 0 or not proof.evidence_id
                or len(proof.evidence_id) > 256):
            raise RuntimeError("commercial_settlement_provider_provenance_invalid")
        scope_check()
        def result(row, *, verified: bool) -> CommercialSettlementOutcome:
            refunded = proof.verified_refunded_minor if verified else None
            if refunded is not None and (type(refunded) is not int or not 0 <= refunded <= row.total_minor
                    or not proof.refund_observed_at or proof.refund_observation_status != "complete_payment_lifetime"
                    or bool(refunded) != bool(proof.refund_evidence_ids) or bool(refunded) != (proof.status == "refunded")
                    or len(set(proof.refund_evidence_ids)) != len(proof.refund_evidence_ids)):
                raise RuntimeError("commercial_refund_observation_invalid")
            return CommercialSettlementOutcome(
                order_id=order_id, invoice_id=row.invoice_id,
                billing_status=row.status.value, paid_minor=row.paid_minor,
                total_minor=row.total_minor, provider_verified=verified,
                evidence_id=proof.evidence_id,
                provider_status=proof.status, verified_refunded_minor=refunded,
                verified_net_minor=row.total_minor - refunded if refunded is not None else None,
                refund_evidence_ids=proof.refund_evidence_ids if refunded is not None else (),
                refund_observed_at=proof.refund_observed_at if refunded is not None else None,
                refund_observation_status=proof.refund_observation_status if verified else "capture_unverified",
            )

        if proof.status in {"refunded", "succeeded"} and invoice.status in {
                InvoiceLifecycleStatus.PAID, InvoiceLifecycleStatus.CREDITED} and invoice.paid_minor == invoice.total_minor:
            recorded = self._purchases.invoices.verified_commercial_payment_id(
                tenant_id=tenant_id, business_id=business_id, invoice_id=invoice.invoice_id,
                provider_name=proof.provider_name, external_reference=proof.external_reference,
                merchant_digest=self._hash(proof.merchant_id))
            if recorded != proof.evidence_id:
                label = "refunded" if proof.status == "refunded" else "paid"
                raise RuntimeError(f"commercial_settlement_{label}_without_matching_proof")
            if proof.provider_name == "yookassa":
                self._purchases.invoices.record_live_merchant_verification(
                    tenant_id=tenant_id, business_id=business_id, invoice_id=invoice.invoice_id,
                    external_reference=proof.external_reference, merchant_digest=self._hash(proof.merchant_id),
                    evidence_id=proof.evidence_id)
            return result(invoice, verified=True)
        if proof.status != "succeeded":
            return result(invoice, verified=False)
        # PSP proof covers the *full* checkout amount. Applying it to an
        # already partially paid invoice would falsely turn mixed/manual money
        # into a verified customer entitlement and could double count receipts.
        if invoice.status is InvoiceLifecycleStatus.PARTIALLY_PAID:
            raise RuntimeError("commercial_settlement_mixed_invoice_payments_not_supported")
        if invoice.status is not InvoiceLifecycleStatus.ISSUED or invoice.paid_minor != 0:
            raise RuntimeError("commercial_settlement_invoice_closed")
        # Same PSP payment identity always resolves to one semantic mutation.
        # Canonical InvoiceRegistry owns idempotency, concurrency and history.
        key = "settlement:" + self._hash(
            tenant_id + ":" + business_id + ":" + invoice.invoice_id + ":" +
            proof.provider_name + ":" + proof.external_reference
        )
        updated = self._purchases.invoices.record_payment(
            tenant_id=tenant_id, business_id=business_id,
            invoice_id=invoice.invoice_id, idempotency_key=key,
            amount_minor=invoice.total_minor,
            event_metadata={
                "evidence_ids": (proof.evidence_id,),
                "provenance": {
                    "authority": "verified_psp",
                    "provider": proof.provider_name,
                    "merchant_digest": self._hash(proof.merchant_id), "live_merchant_verified": proof.live_merchant_verified,
                    "external_reference_digest": self._hash(proof.external_reference),
                },
            },
        )
        if (updated.status is not InvoiceLifecycleStatus.PAID
                or updated.paid_minor != updated.total_minor):
            raise RuntimeError("commercial_settlement_incomplete_financial_posting")
        return result(updated, verified=True)


__all__ = ["CANON_PHASE18_COMMERCIAL_SETTLEMENT",
           "ProviderSettlementEvidence", "CommercialSettlementOutcome",
           "CommercialSettlementReconciler"]




def _minor(value: object) -> int:
    if not isinstance(value, str):
        raise RuntimeError("commercial_psp_amount_untrusted")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise RuntimeError("commercial_psp_amount_invalid") from exc
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        raise RuntimeError("commercial_psp_amount_invalid")
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise RuntimeError("commercial_psp_amount_invalid")
    return int(cents)


def _mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError("commercial_psp_response_invalid")
    return value



@dataclass(frozen=True)
class YooKassaCommercialAuthority:
    """One merchant-scoped adapter, settlement verifier and reversal reader.

    create_payment and fetch_payment are trusted server effects, not network
    clients constructed inside Billing. The fetch effect MUST retrieve the
    current payment from the authenticated merchant API and raise on failure.
    """
    merchant_id: str
    create_payment: Callable[..., object]
    fetch_payment: Callable[[str], object]
    checkout_reader: Any
    fetch_refund: Callable[[str], object] | None = None
    refund_reference_reader: Callable[..., str | None] | None = None
    refund_records_reader: Callable[..., dict] | None = None

    def __post_init__(self) -> None:
        if not self.merchant_id or not self.merchant_id.strip():
            raise ValueError("commercial_yookassa_merchant_required")
        if not callable(self.create_payment) or not callable(self.fetch_payment):
            raise TypeError("commercial_yookassa_sealed_effects_required")

    def _require_live_merchant(self, snapshot):
        if snapshot.get("test") is not False or not isinstance(snapshot.get("recipient"), dict) or snapshot["recipient"].get("account_id") != self.merchant_id:
            raise ValueError("commercial_yookassa_live_merchant_required")

    def create_checkout(self, request: PaymentCheckoutRequest) -> PaymentCheckoutSession:
        req = request.normalized_copy()
        if req.currency != "RUB":
            raise ValueError("commercial_yookassa_rub_only")
        metadata = {**dict(req.metadata), "tenant_id": req.tenant_id}
        required = ("business_id", "order_id", "invoice_id", "program_id")
        if any(not isinstance(metadata.get(k), str) or not metadata[k].strip() for k in required):
            raise ValueError("commercial_yookassa_checkout_binding_required")
        payment = _mapping(self.create_payment(
            amount_minor=req.amount_minor, currency=req.currency,
            customer_id=req.customer_reference, description=req.description,
            idempotency_key=req.idempotency_key, metadata=metadata,
        ))
        self._require_live_merchant(payment)
        if (payment.get("status") != "pending" or payment.get("paid") is not False
                or not isinstance(payment.get("id"), str) or not payment["id"]
                or _minor(_mapping(payment.get("amount")).get("value")) != req.amount_minor
                or _mapping(payment["amount"]).get("currency") != "RUB"
                or any(_mapping(payment.get("metadata")).get(k) != v for k, v in metadata.items())):
            raise RuntimeError("commercial_yookassa_checkout_unverified")
        confirmation = _mapping(payment.get("confirmation"))
        return PaymentCheckoutSession(
            tenant_id=req.tenant_id, provider_name="yookassa",
            external_reference=payment["id"], checkout_url=confirmation.get("confirmation_url", ""),
            status="pending", amount_minor=req.amount_minor, currency="RUB",
        ).normalized_copy()

    def _verified_snapshot(self, *, tenant_id: str, business_id: str,
                           provider_name: str, external_reference: str,
                           order_id: str, invoice_id: str, amount_minor: int,
                           currency: str) -> Mapping[str, Any]:
        if provider_name != "yookassa" or currency != "RUB":
            raise RuntimeError("commercial_yookassa_provider_mismatch")
        snapshot = _mapping(self.fetch_payment(external_reference))
        self._require_live_merchant(snapshot)
        expected_meta = dict(
            tenant_id=tenant_id, business_id=business_id,
            order_id=order_id, invoice_id=invoice_id,
        )
        md = _mapping(snapshot.get("metadata"))
        amount = _mapping(snapshot.get("amount"))
        if (snapshot.get("id") != external_reference
                or any(md.get(k) != v for k, v in expected_meta.items())
                or amount.get("currency") != currency
                or _minor(amount.get("value")) != amount_minor
                or snapshot.get("status") not in ("pending", "waiting_for_capture", "succeeded", "canceled")):
            raise RuntimeError("commercial_yookassa_provenance_mismatch")
        return snapshot

    def _refund_observation(self, checkout, aggregate: int | None, observed_at: str) -> dict:
        if aggregate is None or self.refund_records_reader is None or self.fetch_refund is None:
            return {"refund_observation_status": "refund_aggregate_or_records_unavailable"}
        try:
            records = self.refund_records_reader(
                tenant_id=checkout.tenant_id, business_id=checkout.business_id, invoice_id=checkout.invoice_id,
                provider_name=checkout.provider_name, currency=checkout.currency)
        except (RuntimeError, ValueError):
            return {"refund_observation_status": "refund_records_invalid"}
        verified = {}
        for ref, (amount, record_id) in records.items():
            try:
                obj = _mapping(self.fetch_refund(ref))
                same = (obj.get("id") == ref and obj.get("payment_id") == checkout.external_reference
                        and _mapping(obj.get("amount")).get("currency") == checkout.currency
                        and _minor(obj["amount"].get("value")) == amount and obj.get("status") in {"pending", "succeeded", "canceled"})
            except (RuntimeError, ValueError, TimeoutError, OSError):
                return {"refund_observation_status": "refund_provider_read_unavailable"}
            if not same:
                return {"refund_observation_status": "refund_record_provider_mismatch"}
            if obj["status"] == "pending":
                return {"refund_observation_status": "refund_pending"}
            if obj["status"] == "succeeded":
                verified[record_id] = amount
        if sum(verified.values()) != aggregate:
            return {"refund_observation_status": "refund_history_incomplete"}
        return {"verified_refunded_minor": aggregate, "refund_evidence_ids": tuple(sorted(verified)),
                "refund_observed_at": observed_at, "refund_observation_status": "complete_payment_lifetime"}

    def fetch_settlement_evidence(self, *, tenant_id: str, business_id: str,
                                  provider_name: str, external_reference: str) -> ProviderSettlementEvidence:
        checkout = self.checkout_reader(
            tenant_id=tenant_id, business_id=business_id,
            provider_name=provider_name, external_reference=external_reference,
        )
        if (checkout is None or (checkout.tenant_id, checkout.business_id) != (tenant_id, business_id)
                or checkout.provider_name != provider_name or checkout.external_reference != external_reference):
            raise RuntimeError("commercial_yookassa_checkout_not_bound")
        snapshot = self._verified_snapshot(
            tenant_id=tenant_id, business_id=business_id,
            provider_name=provider_name, external_reference=external_reference,
            order_id=checkout.order_id, invoice_id=checkout.invoice_id,
            amount_minor=checkout.amount_minor, currency=checkout.currency,
        )
        observed_at = utc_now_iso()
        refunded = snapshot.get("refunded_amount")
        aggregate = None
        if refunded is not None:
            refunded_amount = _mapping(refunded)
            if refunded_amount.get("currency") != "RUB":
                raise RuntimeError("commercial_yookassa_refund_currency_invalid")
            refund_value = refunded_amount.get("value")
            if not isinstance(refund_value, str):
                raise RuntimeError("commercial_yookassa_refund_amount_invalid")
            try:
                refund_decimal = Decimal(refund_value)
            except InvalidOperation as exc:
                raise RuntimeError("commercial_yookassa_refund_amount_invalid") from exc
            if (not refund_decimal.is_finite() or refund_decimal < 0 or refund_decimal.as_tuple().exponent < -2
                    or refund_decimal * 100 > checkout.amount_minor):
                raise RuntimeError("commercial_yookassa_refund_amount_invalid")
            aggregate = int(refund_decimal * 100)
        confirmed = (
            snapshot.get("status") == "succeeded"
            and snapshot.get("paid") is True
            and bool(snapshot.get("captured_at"))
        )
        refunded_after_capture = confirmed and aggregate is not None and aggregate > 0
        observation = self._refund_observation(checkout, aggregate, observed_at) if confirmed else {}
        return ProviderSettlementEvidence(
            provider_name="yookassa", merchant_id=self.merchant_id,
            external_reference=external_reference, order_id=checkout.order_id,
            invoice_id=checkout.invoice_id, tenant_id=tenant_id, business_id=business_id,
            currency=checkout.currency, amount_minor=checkout.amount_minor,
            status="refunded" if refunded_after_capture else "succeeded" if confirmed else "pending",
            evidence_id="yookassa:payment:" + external_reference, live_merchant_verified=True, **observation,
        )

    def reversal_reader(self, *, tenant_id: str, business_id: str,
                        order_id: str, invoice_id: str) -> bool:
        checkout = self.checkout_reader(
            tenant_id=tenant_id, business_id=business_id,
            order_id=order_id, invoice_id=invoice_id,
        )
        if (checkout is None or (checkout.tenant_id, checkout.business_id) != (tenant_id, business_id)
                or checkout.order_id != order_id or checkout.invoice_id != invoice_id):
            raise RuntimeError("commercial_yookassa_reversal_checkout_missing")
        snapshot = self._verified_snapshot(
            tenant_id=tenant_id, business_id=business_id,
            provider_name=checkout.provider_name, external_reference=checkout.external_reference,
            order_id=order_id, invoice_id=invoice_id,
            amount_minor=checkout.amount_minor, currency=checkout.currency,
        )
        if self.refund_reference_reader is not None:
            refund_id = self.refund_reference_reader(
                tenant_id=tenant_id, business_id=business_id,
                order_id=order_id, invoice_id=invoice_id,
            )
            if refund_id is not None:
                if not isinstance(refund_id, str) or not refund_id:
                    raise RuntimeError("commercial_yookassa_refund_reference_invalid")
                if self.fetch_refund is None:
                    raise RuntimeError("commercial_yookassa_refund_verifier_missing")
                refund = _mapping(self.fetch_refund(refund_id))
                if (refund.get("id") != refund_id
                        or refund.get("payment_id") != checkout.external_reference
                        or _mapping(refund.get("amount")).get("currency") != checkout.currency
                        or _minor(_mapping(refund["amount"]).get("value")) > checkout.amount_minor
                        or refund.get("status") not in ("pending", "succeeded", "canceled")):
                    raise RuntimeError("commercial_yookassa_refund_binding_invalid")
                if refund["status"] == "succeeded":
                    return True
                if refund["status"] == "pending":
                    return True  # deny access while the refund state is unresolved
        refunded = snapshot.get("refunded_amount")
        if refunded is not None:
            obj = _mapping(refunded)
            if obj.get("currency") != checkout.currency:
                raise RuntimeError("commercial_yookassa_refund_currency_invalid")
            # YooKassa may report a zero refunded amount; never treat unknown as zero.
            value = obj.get("value")
            if value not in ("0.00", "0.0", "0"):
                return True  # conservatively deny on any refund or malformed amount
        return not (snapshot.get("status") == "succeeded"
                    and snapshot.get("paid") is True and bool(snapshot.get("captured_at")))


__all__ = [ "YooKassaCommercialAuthority"]
