from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from typing import Any

from application.ontology import EventFactLifecycleWriter, read_event_fact_rows
from billing.commercial_cycle_contract import InvoiceLifecycleStatus
from billing.invoice_lifecycle import CommercialInvoiceEnvelope, InvoiceLifecycleService
from reliability.idempotency_contract import IdempotencyStore

CANON_BILLING_INVOICE_PROJECTOR = True
CANON_BILLING_INVOICE_LIFECYCLE_OWNER = True
INVOICE_SCHEMA_VERSION = 1

INVOICE_CREATED = "invoice.created"
INVOICE_ISSUED = "invoice.issued"
INVOICE_PAYMENT_RECORDED = "invoice.payment_recorded"
INVOICE_LIVE_MERCHANT_VERIFIED = "invoice.live_merchant_verified"  # observation only, not a lifecycle transition
INVOICE_VOIDED = "invoice.voided"
INVOICE_CREDITED = "invoice.credited"
INVOICE_UNCOLLECTIBLE = "invoice.uncollectible"
INVOICE_FACT_TYPES = frozenset(
    {
        INVOICE_CREATED,
        INVOICE_ISSUED,
        INVOICE_PAYMENT_RECORDED,
        INVOICE_VOIDED,
        INVOICE_CREDITED,
        INVOICE_UNCOLLECTIBLE,
    }
)


class InvoiceNotFound(LookupError):
    pass


class InvoiceHistoryInvariantViolation(RuntimeError):
    pass


def _time_ms(value: int | None) -> int:
    return int(time.time() * 1000) if value is None else max(0, int(value))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _datetime(value: object, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise InvoiceHistoryInvariantViolation(f"invoice history has invalid {field_name}") from exc
    if parsed.tzinfo is None:
        raise InvoiceHistoryInvariantViolation(f"invoice history has naive {field_name}")
    return parsed


def _payload(invoice: CommercialInvoiceEnvelope) -> dict[str, object]:
    invoice.validate()
    return {
        "schema_version": INVOICE_SCHEMA_VERSION,
        "business_id": invoice.business_id,
        "subscription_id": invoice.subscription_id,
        "currency": invoice.currency,
        "subtotal_minor": invoice.subtotal_minor,
        "tax_minor": invoice.tax_minor,
        "total_minor": invoice.total_minor,
        "status": invoice.status.value,
        "issued_at": _iso(invoice.issued_at),
        "due_at": _iso(invoice.due_at),
        "paid_minor": invoice.paid_minor,
        "metadata": dict(invoice.metadata),
    }


def _from_payload(*, tenant_id: str, business_id: str, invoice_id: str, payload: dict[str, object]) -> CommercialInvoiceEnvelope:
    if payload.get("schema_version") != INVOICE_SCHEMA_VERSION:
        raise InvoiceHistoryInvariantViolation("invoice history has unsupported schema_version")
    if str(payload.get("business_id") or "") != str(business_id):
        raise InvoiceHistoryInvariantViolation("invoice history business_id does not match fact scope")
    try:
        status = InvoiceLifecycleStatus(str(payload.get("status") or ""))
        invoice = CommercialInvoiceEnvelope(
            tenant_id=str(tenant_id),
            invoice_id=str(invoice_id),
            business_id=str(business_id),
            subscription_id=(str(payload["subscription_id"]) if payload.get("subscription_id") is not None else None),
            currency=str(payload.get("currency") or ""),
            subtotal_minor=int(payload.get("subtotal_minor") or 0),
            tax_minor=int(payload.get("tax_minor") or 0),
            total_minor=int(payload.get("total_minor") or 0),
            status=status,
            issued_at=_datetime(payload.get("issued_at"), field_name="issued_at"),
            due_at=_datetime(payload.get("due_at"), field_name="due_at"),
            paid_minor=int(payload.get("paid_minor") or 0),
            metadata=dict(payload.get("metadata") or {}),
        )
        invoice.validate()
        return invoice
    except InvoiceHistoryInvariantViolation:
        raise
    except (TypeError, ValueError) as exc:
        raise InvoiceHistoryInvariantViolation("invoice history has invalid snapshot") from exc


def _immutable_key(invoice: CommercialInvoiceEnvelope) -> tuple[object, ...]:
    return (
        invoice.tenant_id,
        invoice.invoice_id,
        invoice.business_id,
        invoice.subscription_id,
        invoice.currency,
        invoice.subtotal_minor,
        invoice.tax_minor,
        invoice.total_minor,
    )


def _live_observation_payload(invoice, evidence_id, merchant_digest, external_digest):
    return {"capture_evidence_id": evidence_id, "merchant_digest": merchant_digest, "external_reference_digest": external_digest,
            "amount_minor": invoice.total_minor, "currency": invoice.currency}


class InvoiceProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, invoice_id: str | None = None, fact_types: frozenset[str] = INVOICE_FACT_TYPES) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=fact_types, entity_id=invoice_id, include_provenance=True, include_evidence=True)

    def get(self, *, tenant_id: str, business_id: str, invoice_id: str) -> CommercialInvoiceEnvelope:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        if not facts:
            raise InvoiceNotFound(f"invoice not found: {invoice_id}")
        created = [row for row in facts if row["fact_type"] == INVOICE_CREATED]
        if len(created) != 1 or facts[0] is not created[0]:
            raise InvoiceHistoryInvariantViolation("invoice history must begin with exactly one create fact")
        current = _from_payload(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id, payload=dict(created[0]["payload"]))
        for row in facts[1:]:
            if row["fact_type"] == INVOICE_CREATED:
                raise InvoiceHistoryInvariantViolation("invoice history contains multiple create facts")
            candidate = _from_payload(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id, payload=dict(row["payload"]))
            if _immutable_key(candidate) != _immutable_key(current):
                raise InvoiceHistoryInvariantViolation("invoice immutable identity or money fields were rewritten")
            lifecycle = InvoiceLifecycleService()
            try:
                if row["fact_type"] == INVOICE_ISSUED:
                    expected = lifecycle.issue(current, issued_at=candidate.issued_at, due_at=candidate.due_at)
                elif row["fact_type"] == INVOICE_PAYMENT_RECORDED:
                    delta = candidate.paid_minor - current.paid_minor
                    if delta <= 0:
                        raise ValueError("payment transition must increase paid_minor")
                    expected = lifecycle.record_payment(current, amount_minor=delta)
                elif row["fact_type"] == INVOICE_VOIDED:
                    expected = lifecycle.void(current)
                elif row["fact_type"] == INVOICE_CREDITED:
                    expected = lifecycle.credit(current)
                elif row["fact_type"] == INVOICE_UNCOLLECTIBLE:
                    expected = lifecycle.mark_uncollectible(current)
                else:
                    raise ValueError("unknown invoice fact type")
            except ValueError as exc:
                raise InvoiceHistoryInvariantViolation("invoice history contains illegal lifecycle transition") from exc
            if candidate != expected:
                raise InvoiceHistoryInvariantViolation("invoice fact snapshot does not match canonical lifecycle transition")
            current = candidate
        return current

    def has_verified_commercial_settlement(
        self, *, tenant_id: str, business_id: str, invoice_id: str,
        provider_name: str, external_reference: str,
    ) -> bool:
        return self.verified_commercial_payment_id(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            provider_name=provider_name, external_reference=external_reference, include_credited=False) is not None

    def verified_commercial_payment_id(self, *, tenant_id: str, business_id: str, invoice_id: str,
                                       provider_name: str, external_reference: str, include_credited: bool = True, merchant_digest: str | None = None, require_live_merchant: bool = False) -> str | None:
        proof = self.verified_commercial_payment_proof(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            provider_name=provider_name, external_reference=external_reference, include_credited=include_credited, merchant_digest=merchant_digest, require_live_merchant=require_live_merchant)
        return proof[0] if proof else None

    def verified_commercial_payment_proof(self, *, tenant_id: str, business_id: str, invoice_id: str,
                                          provider_name: str, external_reference: str, include_credited: bool = True,
                                          merchant_digest: str | None = None, require_live_merchant: bool = False) -> tuple[str, int] | None:
        """Verify a *whole* commercial invoice from canonical immutable facts.

        A CREDITED invoice retains an original proven capture; credit itself
        is neither payment nor refund evidence. Manual, mixed and unbound
        payments remain unverified. No second financial ledger is created.
        """
        invoice = self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        admissible = {InvoiceLifecycleStatus.PAID}
        if include_credited:
            admissible.add(InvoiceLifecycleStatus.CREDITED)
        if invoice.status not in admissible or invoice.paid_minor != invoice.total_minor:
            return None
        if not isinstance(provider_name, str) or not provider_name.strip():
            raise ValueError("commercial_provider_name_required")
        if not isinstance(external_reference, str) or not external_reference.strip():
            raise ValueError("commercial_external_reference_required")
        digest = sha256(external_reference.encode("utf-8")).hexdigest()
        payments = [
            fact for fact in self._facts(
                tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            ) if fact["fact_type"] == INVOICE_PAYMENT_RECORDED
        ]
        if len(payments) != 1:
            return None
        fact = payments[0]
        evidence_ids = fact["evidence_ids"]
        provenance = fact["provenance"]
        valid = (
            fact["source"] == "invoice_registry"
            and len(evidence_ids) == 1
            and isinstance(evidence_ids[0], str)
            and 0 < len(evidence_ids[0]) <= 256
            and provenance.get("authority") == "verified_psp"
            and provenance.get("provider") == provider_name
            and provenance.get("external_reference_digest") == digest
            and isinstance(provenance.get("merchant_digest"), str)
            and len(provenance["merchant_digest"]) == 64
            and (merchant_digest is None or provenance["merchant_digest"] == merchant_digest)
            and fact["payload"].get("paid_minor") == invoice.total_minor
        )
        if not valid:
            return None
        if require_live_merchant and provider_name == "yookassa" and provenance.get("live_merchant_verified") is not True:
            expected = _live_observation_payload(invoice, evidence_ids[0], provenance["merchant_digest"], digest)
            observed = self._facts(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
                                   fact_types=frozenset({INVOICE_LIVE_MERCHANT_VERIFIED}))
            if len(observed) != 1 or observed[0]["source"] != "invoice_registry" or observed[0]["payload"] != expected or observed[0]["evidence_ids"] != evidence_ids or observed[0]["provenance"].get("authority") != "verified_psp_live_merchant":
                return None
        return evidence_ids[0], int(fact["observed_at_ms"])

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[CommercialInvoiceEnvelope, ...]:
        ids = sorted({str(row["entity_id"]) for row in self._facts(tenant_id=tenant_id, business_id=business_id)})
        return tuple(self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=value) for value in ids)


    def has_verified_psp_payment_evidence(
        self, *, tenant_id: str, business_id: str,
        invoice_id: str, evidence_id: str,
    ) -> bool:
        """Read PSP proof only from the canonical immutable invoice facts."""
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise ValueError("invoice_payment_evidence_id_required")
        matches = [
            fact for fact in self._facts(
                tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            )
            if fact["fact_type"] == INVOICE_PAYMENT_RECORDED
            and evidence_id in fact["evidence_ids"]
        ]
        if len(matches) > 1:
            raise InvoiceHistoryInvariantViolation("duplicate PSP evidence in invoice history")
        if matches and (
            matches[0]["source"] != "invoice_registry"
            or matches[0]["provenance"].get("authority") != "verified_psp"
        ):
            raise InvoiceHistoryInvariantViolation("PSP evidence lacks canonical billing provenance")
        return bool(matches)


class InvoiceRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = InvoiceProjector(event_store)
        self._lifecycle = InvoiceLifecycleService()
        self._writer = EventFactLifecycleWriter(
            event_store=event_store,
            idempotency_store=idempotency_store,
            namespace="invoice_fact",
            source="invoice_registry",
            id_prefix="invoice",
        )

    @staticmethod
    def _state_token(invoice: CommercialInvoiceEnvelope) -> str:
        return "|".join(
            (
                invoice.status.value,
                str(invoice.paid_minor),
                _iso(invoice.issued_at) or "",
                _iso(invoice.due_at) or "",
                repr(sorted(dict(invoice.metadata).items())),
            )
        )

    @staticmethod
    def _business_id(value: str) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ValueError("business_id is required")
        return normalized

    def create(
        self,
        *,
        business_id: str,
        invoice: CommercialInvoiceEnvelope,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        invoice.validate()
        business_id = self._business_id(business_id)
        if invoice.business_id and str(invoice.business_id).strip() != business_id:
            raise ValueError("invoice business_id does not match canonical fact scope")
        if not invoice.business_id:
            invoice = replace(invoice, business_id=business_id)
        payload = _payload(invoice)
        try:
            current = self._projector.get(
                tenant_id=invoice.tenant_id, business_id=business_id, invoice_id=invoice.invoice_id
            )
        except InvoiceNotFound:
            current = None
        if current is not None:
            if _payload(current) != payload:
                raise ValueError("invoice already exists with different canonical state")
            self._writer.repair_existing(
                tenant_id=invoice.tenant_id,
                business_id=business_id,
                entity_id=invoice.invoice_id,
                operation="create",
                idempotency_key=idempotency_key,
                fact_type=INVOICE_CREATED,
                payload=payload,
                event_metadata=event_metadata,
            )
            return current
        self._writer.append_once(
            tenant_id=invoice.tenant_id,
            business_id=business_id,
            entity_id=invoice.invoice_id,
            operation="create",
            idempotency_key=idempotency_key,
            fact_type=INVOICE_CREATED,
            payload=payload,
            occurred_at_ms=_time_ms(occurred_at_ms),
            event_metadata=event_metadata,
        )
        return self.get(tenant_id=invoice.tenant_id, business_id=business_id, invoice_id=invoice.invoice_id)

    def _existing_transition(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        operation: str,
        idempotency_key: str,
        fact_type: str,
        event_metadata: dict[str, object] | None,
    ) -> tuple[CommercialInvoiceEnvelope, CommercialInvoiceEnvelope] | None:
        event = self._writer.find_existing_for_key(
            tenant_id=tenant_id,
            business_id=business_id,
            entity_id=invoice_id,
            operation=operation,
            idempotency_key=idempotency_key,
            fact_type=fact_type,
            event_metadata=event_metadata,
        )
        if event is None:
            return None
        fact_id = str(event.get("event_id") or "")
        facts = self._projector._facts(
            tenant_id=tenant_id,
            business_id=business_id,
            invoice_id=invoice_id,
        )
        for index, row in enumerate(facts):
            if str(row["fact_id"]) != fact_id:
                continue
            if index == 0:
                raise InvoiceHistoryInvariantViolation("invoice transition replay has no prior state")
            before = _from_payload(
                tenant_id=tenant_id,
                business_id=business_id,
                invoice_id=invoice_id,
                payload=dict(facts[index - 1]["payload"]),
            )
            result = _from_payload(
                tenant_id=tenant_id,
                business_id=business_id,
                invoice_id=invoice_id,
                payload=dict(row["payload"]),
            )
            return before, result
        raise InvoiceHistoryInvariantViolation("invoice durable transition is missing from canonical history")

    @staticmethod
    def _assert_replay_result(
        *,
        expected: CommercialInvoiceEnvelope,
        durable: CommercialInvoiceEnvelope,
    ) -> CommercialInvoiceEnvelope:
        if expected != durable:
            raise ValueError("invoice replay conflicts with durable transition")
        return durable

    def _transition(
        self,
        *,
        business_id: str,
        current: CommercialInvoiceEnvelope,
        candidate: CommercialInvoiceEnvelope,
        idempotency_key: str,
        operation: str,
        fact_type: str,
        occurred_at_ms: int | None,
        event_metadata: dict[str, object] | None,
    ) -> CommercialInvoiceEnvelope:
        if _immutable_key(candidate) != _immutable_key(current):
            raise ValueError("invoice transition cannot rewrite immutable identity or money fields")
        if candidate == current:
            return current
        self._writer.append_transition_once(
            tenant_id=current.tenant_id,
            business_id=business_id,
            entity_id=current.invoice_id,
            expected_state_token=self._state_token(current),
            operation=operation,
            idempotency_key=idempotency_key,
            fact_type=fact_type,
            payload=_payload(candidate),
            occurred_at_ms=_time_ms(occurred_at_ms),
            event_metadata=event_metadata,
        )
        return self.get(tenant_id=current.tenant_id, business_id=business_id, invoice_id=current.invoice_id)

    def issue(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        idempotency_key: str,
        issued_at: datetime | None = None,
        due_at: datetime | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        business_id = self._business_id(business_id)
        replay = self._existing_transition(
            tenant_id=tenant_id,
            business_id=business_id,
            invoice_id=invoice_id,
            operation="issue",
            idempotency_key=idempotency_key,
            fact_type=INVOICE_ISSUED,
            event_metadata=event_metadata,
        )
        if replay is not None:
            before, durable = replay
            expected = self._lifecycle.issue(
                before,
                issued_at=durable.issued_at if issued_at is None else issued_at,
                due_at=due_at,
            )
            return self._assert_replay_result(expected=expected, durable=durable)
        current = self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        candidate = self._lifecycle.issue(current, issued_at=issued_at, due_at=due_at)
        return self._transition(
            business_id=business_id,
            current=current,
            candidate=candidate,
            idempotency_key=idempotency_key,
            operation="issue",
            fact_type=INVOICE_ISSUED,
            occurred_at_ms=occurred_at_ms,
            event_metadata=event_metadata,
        )

    def record_payment(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        idempotency_key: str,
        amount_minor: int,
        paid_at: datetime | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        business_id = self._business_id(business_id)
        replay = self._existing_transition(
            tenant_id=tenant_id,
            business_id=business_id,
            invoice_id=invoice_id,
            operation="record_payment",
            idempotency_key=idempotency_key,
            fact_type=INVOICE_PAYMENT_RECORDED,
            event_metadata=event_metadata,
        )
        if replay is not None:
            before, durable = replay
            expected = self._lifecycle.record_payment(before, amount_minor=amount_minor, paid_at=paid_at)
            return self._assert_replay_result(expected=expected, durable=durable)
        current = self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        candidate = self._lifecycle.record_payment(current, amount_minor=amount_minor, paid_at=paid_at)
        return self._transition(
            business_id=business_id,
            current=current,
            candidate=candidate,
            idempotency_key=idempotency_key,
            operation="record_payment",
            fact_type=INVOICE_PAYMENT_RECORDED,
            occurred_at_ms=occurred_at_ms,
            event_metadata=event_metadata,
        )

    def _terminal_transition(
        self, *, tenant_id: str, business_id: str, invoice_id: str,
        idempotency_key: str, operation: str, fact_type: str, transform: Any,
        occurred_at_ms: int | None, event_metadata: dict[str, object] | None,
    ) -> CommercialInvoiceEnvelope:
        business_id = self._business_id(business_id)
        replay = self._existing_transition(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            operation=operation, idempotency_key=idempotency_key,
            fact_type=fact_type, event_metadata=event_metadata,
        )
        if replay is not None:
            before, durable = replay
            return self._assert_replay_result(expected=transform(before), durable=durable)
        current = self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        return self._transition(
            business_id=business_id, current=current, candidate=transform(current),
            idempotency_key=idempotency_key, operation=operation, fact_type=fact_type,
            occurred_at_ms=occurred_at_ms, event_metadata=event_metadata,
        )

    def void(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        return self._terminal_transition(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            idempotency_key=idempotency_key, operation="void", fact_type=INVOICE_VOIDED,
            transform=self._lifecycle.void, occurred_at_ms=occurred_at_ms, event_metadata=event_metadata,
        )

    def credit(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        return self._terminal_transition(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            idempotency_key=idempotency_key, operation="credit", fact_type=INVOICE_CREDITED,
            transform=self._lifecycle.credit, occurred_at_ms=occurred_at_ms, event_metadata=event_metadata,
        )

    def mark_uncollectible(
        self,
        *,
        tenant_id: str,
        business_id: str,
        invoice_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> CommercialInvoiceEnvelope:
        return self._terminal_transition(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            idempotency_key=idempotency_key, operation="mark_uncollectible", fact_type=INVOICE_UNCOLLECTIBLE,
            transform=self._lifecycle.mark_uncollectible, occurred_at_ms=occurred_at_ms, event_metadata=event_metadata,
        )

    def get(self, *, tenant_id: str, business_id: str, invoice_id: str) -> CommercialInvoiceEnvelope:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)

    def has_verified_psp_payment_evidence(
        self, *, tenant_id: str, business_id: str,
        invoice_id: str, evidence_id: str,
    ) -> bool:
        return self._projector.has_verified_psp_payment_evidence(
            tenant_id=tenant_id, business_id=business_id,
            invoice_id=invoice_id, evidence_id=evidence_id,
        )

    def has_verified_commercial_settlement(
        self, *, tenant_id: str, business_id: str, invoice_id: str,
        provider_name: str, external_reference: str,
    ) -> bool:
        return self._projector.has_verified_commercial_settlement(
            tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
            provider_name=provider_name, external_reference=external_reference)

    def verified_commercial_payment_id(self, *, tenant_id: str, business_id: str, invoice_id: str,
                                       provider_name: str, external_reference: str, merchant_digest: str | None = None,
                                       require_live_merchant: bool = False) -> str | None:
        return self._projector.verified_commercial_payment_id(tenant_id=tenant_id, business_id=business_id,
            invoice_id=invoice_id, provider_name=provider_name, external_reference=external_reference,
            merchant_digest=merchant_digest, require_live_merchant=require_live_merchant)

    def record_live_merchant_verification(self, *, tenant_id, business_id, invoice_id, external_reference, merchant_digest, evidence_id) -> None:
        """Append matching trusted merchant readback, not a second payment."""
        scope = dict(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id,
                     provider_name="yookassa", external_reference=external_reference, merchant_digest=merchant_digest)
        if self.verified_commercial_payment_id(**scope) != evidence_id:
            raise RuntimeError("live_merchant_observation_capture_mismatch")
        if self.verified_commercial_payment_id(**scope, require_live_merchant=True) == evidence_id:
            return
        invoice = self.get(tenant_id=tenant_id, business_id=business_id, invoice_id=invoice_id)
        digest = sha256(external_reference.encode()).hexdigest()
        self._writer.append_once(tenant_id=tenant_id, business_id=business_id, entity_id=invoice_id,
            operation="verify_live_merchant", idempotency_key="live:" + digest, fact_type=INVOICE_LIVE_MERCHANT_VERIFIED,
            payload=_live_observation_payload(invoice, evidence_id, merchant_digest, digest), occurred_at_ms=_time_ms(None),
            event_metadata={"evidence_ids": (evidence_id,), "provenance": {"authority": "verified_psp_live_merchant"}})
        if self.verified_commercial_payment_id(**scope, require_live_merchant=True) != evidence_id:
            raise RuntimeError("live_merchant_observation_readback_missing")

    def verified_commercial_payment_proof(self, **scope) -> tuple[str, int] | None:
        return self._projector.verified_commercial_payment_proof(**scope)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[CommercialInvoiceEnvelope, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


__all__ = [
    "CANON_BILLING_INVOICE_LIFECYCLE_OWNER",
    "CANON_BILLING_INVOICE_PROJECTOR",
    "INVOICE_FACT_TYPES",
    "INVOICE_SCHEMA_VERSION",
    "InvoiceHistoryInvariantViolation",
    "InvoiceNotFound",
    "InvoiceProjector",
    "InvoiceRegistry",
]
