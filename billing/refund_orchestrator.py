from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from billing.commercial_cycle_contract import require_commercial_int
from billing.invoice_lifecycle import CommercialInvoiceEnvelope, InvoiceLifecycleService
from billing.ledger_event import LedgerEntry, LedgerPosting, utc_now
from billing.ledger_store import LedgerStoreContract
from billing.lineage import derive_lineage_metadata
from billing.payment_provider_contract import PaymentProviderContract
from billing.recovery_contracts import RefundResult
from billing.recovery_store import RefundStoreContract
from contracts.event_store import canonical_business_event_contract
from core.events.event_types import REFUND_CREATED
from core.tenancy.normalization import require_tenant_id
from observability.tenant_metrics_registry import TenantMetricsRegistry
from runtime.monetization import MonetizationService, RefundRecord
from runtime.monetization import utc_now as monetization_utc_now

CANON_BILLING_REFUND_ORCHESTRATOR = True
CANON_BILLING_REFUND_LIFECYCLE_OWNER = True
CANON_BILLING_REFUND_EVENT_SPINE_PROJECTION = True
_REFUND_EVENT_NAMESPACE = UUID("1632b3d5-3a8f-4e2f-9382-23fb30e8218f")


@dataclass(frozen=True)
class RefundRequest:
    tenant_id: str
    invoice_id: str
    user_id: str
    amount_minor: int
    currency: str
    reason: str
    provider_name: str
    requested_at: datetime = field(default_factory=utc_now)
    idempotency_key: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)

    def validate(self) -> None:
        require_tenant_id(self.tenant_id)
        if not str(self.invoice_id or '').strip():
            raise ValueError('invoice_id is required')
        if not str(self.user_id or '').strip():
            raise ValueError('user_id is required')
        require_commercial_int('amount_minor', self.amount_minor, minimum=1)
        if not str(self.currency or '').strip():
            raise ValueError('currency is required')
        if not str(self.reason or '').strip():
            raise ValueError('reason is required')
        if not str(self.provider_name or '').strip():
            raise ValueError('provider_name is required')
        if self.requested_at.tzinfo is None:
            raise ValueError('requested_at must be timezone-aware')
        if self.idempotency_key is not None and not str(self.idempotency_key).strip():
            raise ValueError('idempotency_key cannot be blank')


class InMemoryRefundStore:
    def __init__(self) -> None:
        self._by_idempotency: dict[tuple[str, str, str], RefundResult] = {}
        self._by_invoice: dict[tuple[str, str], tuple[RefundResult, ...]] = {}

    def save(self, result: RefundResult, *, idempotency_key: str | None = None) -> RefundResult:
        result.validate()
        invoice_key = (str(result.tenant_id), str(result.invoice_id))
        idem = None if idempotency_key is None else (str(idempotency_key).strip() or None)
        if idem:
            key = (invoice_key[0], invoice_key[1], idem)
            existing = self._by_idempotency.get(key)
            if existing is not None:
                if existing != result:
                    raise ValueError('idempotency_key collision for different refund result')
                return existing
        current = list(self._by_invoice.get(invoice_key, ()))
        for item in current:
            if item.refund_id != result.refund_id:
                continue
            if item != result:
                raise ValueError('refund_id collision for different refund result')
            return item
        current.append(result)
        self._by_invoice[invoice_key] = tuple(current)
        if idem:
            self._by_idempotency[(invoice_key[0], invoice_key[1], idem)] = result
        return result

    def get_by_idempotency(self, *, tenant_id: str, invoice_id: str, idempotency_key: str) -> RefundResult | None:
        return self._by_idempotency.get((str(tenant_id), str(invoice_id), str(idempotency_key).strip()))

    def list_for_invoice(self, *, tenant_id: str, invoice_id: str) -> tuple[RefundResult, ...]:
        return tuple(self._by_invoice.get((str(tenant_id), str(invoice_id)), ()))


class _RefundEventSpineProjection:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    @staticmethod
    def _event_id(*, tenant_id: str, business_id: str, refund_id: str) -> str:
        return str(uuid5(_REFUND_EVENT_NAMESPACE, f"{tenant_id}:{business_id}:{refund_id}"))

    def _existing(self, *, tenant_id: str, event_id: str) -> dict[str, Any] | None:
        for event in self._events.iter_events(
            tenant_id=str(tenant_id), start_ms=0, event_type=REFUND_CREATED
        ):
            if str(event.get("event_id") or "") == str(event_id):
                return dict(event)
        return None

    def project(
        self,
        *,
        invoice: CommercialInvoiceEnvelope,
        result: RefundResult,
    ) -> str:
        meta = dict(result.metadata)
        business_id = str(meta.get("business_id") or "").strip()
        if not business_id:
            raise RuntimeError("REFUND_DURABLE_BUSINESS_SCOPE_REQUIRED")
        if business_id != str(invoice.business_id or "").strip():
            raise RuntimeError("REFUND_BUSINESS_SCOPE_CONFLICT")
        actor_id = str(meta.get("actor_id") or "system").strip() or "system"
        event_id = self._event_id(
            tenant_id=result.tenant_id,
            business_id=business_id,
            refund_id=result.refund_id,
        )
        timestamp_ms = int(result.processed_at.timestamp() * 1000)
        raw_evidence = meta.get("evidence_ids")
        evidence_ids = [
            str(item).strip()
            for item in (raw_evidence if isinstance(raw_evidence, (list, tuple, set)) else ())
            if str(item).strip()
        ]
        event = {
            "event_id": event_id,
            "tenant_id": result.tenant_id,
            "user_id": actor_id,
            "source": "billing.refund_orchestrator",
            "event_type": REFUND_CREATED,
            "timestamp_ms": timestamp_ms,
            "decision_id": str(meta.get("decision_id") or "").strip() or None,
            "correlation_id": str(meta.get("correlation_id") or "").strip() or None,
            "payload": {
                "schema_version": 1,
                "business_id": business_id,
                "actor_id": actor_id,
                "agent_id": str(meta.get("agent_id") or "").strip() or None,
                "occurred_at_ms": timestamp_ms,
                "recorded_at_ms": timestamp_ms,
                "causation_id": str(
                    meta.get("causation_id") or meta.get("action_intent_id") or ""
                ).strip()
                or None,
                "evidence_ids": evidence_ids,
                "refund_id": result.refund_id,
                "invoice_id": result.invoice_id,
                "amount_minor": int(result.amount_minor),
                "currency": str(result.currency).upper(),
                "provider_name": result.provider_name,
                "external_reference": result.external_reference,
            },
        }
        existing = self._existing(tenant_id=result.tenant_id, event_id=event_id)
        if existing is not None:
            if canonical_business_event_contract(existing) != canonical_business_event_contract(event):
                raise RuntimeError("REFUND_EVENT_SPINE_CONFLICT")
            return event_id
        try:
            self._events.append_event(event)
        except Exception:
            existing = self._existing(tenant_id=result.tenant_id, event_id=event_id)
            if existing is None or canonical_business_event_contract(existing) != canonical_business_event_contract(event):
                raise
            return event_id
        existing = self._existing(tenant_id=result.tenant_id, event_id=event_id)
        if existing is None:
            raise RuntimeError("REFUND_EVENT_SPINE_APPEND_NOT_DURABLE")
        if canonical_business_event_contract(existing) != canonical_business_event_contract(event):
            raise RuntimeError("REFUND_EVENT_SPINE_CONFLICT")
        return event_id


def read_commercial_refund_records(event_store, *, tenant_id, business_id, invoice_id, provider_name, currency):
    """Read only scoped immutable refund references; a record is not provider success."""
    refs, seen_ids = {}, set()
    for event in event_store.iter_events(tenant_id=tenant_id, start_ms=0, event_type=REFUND_CREATED):
        row = event.get("payload") or {}
        if row.get("invoice_id") != invoice_id or row.get("business_id") != business_id:
            continue
        ref, amount, refund_id = row.get("external_reference"), row.get("amount_minor"), row.get("refund_id")
        if (event.get("tenant_id") != tenant_id or event.get("source") != "billing.refund_orchestrator"
                or row.get("schema_version") != 1 or row.get("provider_name") != provider_name or row.get("currency") != currency
                or not isinstance(ref, str) or not 0 < len(ref) <= 256 or not isinstance(refund_id, str) or not refund_id
                or type(amount) is not int or amount <= 0 or ref in refs or len(refs) >= 100
                or event.get("event_id") in seen_ids
                or type(event.get("timestamp_ms")) is not int or not 0 < event["timestamp_ms"] <= int(utc_now().timestamp() * 1000)
                or row.get("recorded_at_ms") != event["timestamp_ms"]
                or event.get("event_id") != _RefundEventSpineProjection._event_id(
                    tenant_id=tenant_id, business_id=business_id, refund_id=refund_id)):
            raise RuntimeError("commercial_refund_record_conflict")
        seen_ids.add(event["event_id"])
        refs[ref] = (amount, event["event_id"])
    return refs


class RefundOrchestrator:
    def __init__(
        self,
        *,
        provider: PaymentProviderContract,
        ledger_store: LedgerStoreContract,
        monetization_service: MonetizationService,
        invoice_lifecycle: InvoiceLifecycleService | None = None,
        refund_store: RefundStoreContract | None = None,
        event_store: Any | None = None,
        metrics: TenantMetricsRegistry | None = None,
        clearing_account: str = 'billing.accounts.cash',
        contra_revenue_account: str = 'billing.accounts.refunds',
    ) -> None:
        self._provider = provider
        self._ledger_store = ledger_store
        self._monetization_service = monetization_service
        self._invoice_lifecycle = invoice_lifecycle or InvoiceLifecycleService()
        self._refund_store = refund_store or InMemoryRefundStore()
        self._refund_events = None if event_store is None else _RefundEventSpineProjection(event_store)
        self._metrics = metrics
        self._clearing_account = str(clearing_account).strip() or 'billing.accounts.cash'
        self._contra_revenue_account = str(contra_revenue_account).strip() or 'billing.accounts.refunds'

    def refund(
        self,
        *,
        invoice: CommercialInvoiceEnvelope,
        user_id: str,
        amount_minor: int,
        reason: str,
        idempotency_key: str,
        metadata: Mapping[str, object] | None = None,
    ) -> tuple[CommercialInvoiceEnvelope, RefundResult, RefundRecord, LedgerPosting]:
        invoice.validate()
        business_id = str(invoice.business_id or "").strip()
        if self._refund_events is not None and not business_id:
            raise RuntimeError("REFUND_BUSINESS_SCOPE_REQUIRED")
        if business_id and self._refund_events is None:
            raise RuntimeError("REFUND_EVENT_STORE_REQUIRED")
        if invoice.status not in {invoice.status.ISSUED, invoice.status.PARTIALLY_PAID, invoice.status.PAID, invoice.status.UNCOLLECTIBLE, invoice.status.CREDITED}:
            raise ValueError('invoice is not eligible for refund')
        provider_affinity = self._extract_provider_affinity(invoice=invoice, metadata=metadata)
        requested = RefundRequest(
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.invoice_id,
            user_id=str(user_id),
            amount_minor=amount_minor,
            currency=invoice.currency,
            reason=str(reason),
            provider_name=self._provider.provider_name(),
            idempotency_key=str(idempotency_key).strip(),
            metadata=dict(metadata or {}),
        )
        requested.validate()
        if provider_affinity is not None and str(requested.provider_name).strip().lower() != str(provider_affinity).strip().lower():
            raise ValueError('refund provider must match invoice provider affinity')
        existing = self._refund_store.get_by_idempotency(tenant_id=requested.tenant_id, invoice_id=requested.invoice_id, idempotency_key=requested.idempotency_key or '')
        if existing is None and invoice.status is invoice.status.CREDITED:
            raise ValueError('cannot refund a fully credited invoice again')
        if existing is None and requested.amount_minor > int(invoice.paid_minor):
            raise ValueError('refund amount cannot exceed paid_minor')
        if existing is not None:
            self._project_refund_event(invoice=invoice, result=existing)
            stored_posting = self._ledger_store.append(self._build_posting(result=existing))
            replay_refund_record = RefundRecord(
                refund_id=str(existing.refund_id),
                tenant_id=requested.tenant_id,
                user_id=requested.user_id,
                amount_minor=int(existing.amount_minor),
                currency=str(existing.currency).upper(),
                reason=str(existing.metadata.get('reason') or requested.reason),
                status='processed',
                created_at=monetization_utc_now(),
            )
            if _refund_already_applied(invoice, existing.refund_id):
                return invoice, existing, replay_refund_record, stored_posting
            reconciled_invoice = _apply_refund_to_invoice(invoice, refund_id=str(existing.refund_id), amount_minor=int(existing.amount_minor), idempotency_key=requested.idempotency_key, provider_name=existing.provider_name)
            return reconciled_invoice, existing, replay_refund_record, stored_posting
        provider_payload = dict(self._provider.refund(
            invoice_id=requested.invoice_id,
            tenant_id=requested.tenant_id,
            amount_minor=requested.amount_minor,
            currency=requested.currency,
            reason=requested.reason,
            metadata={**dict(requested.metadata), 'idempotency_key': requested.idempotency_key},
        ) or {})
        external_reference = str(provider_payload.get('external_reference') or provider_payload.get('refund_id') or '').strip()
        if not external_reference:
            raise ValueError('provider refund result missing external_reference/refund_id')
        refund_id = str(provider_payload.get('refund_id') or uuid4())
        refund_result = RefundResult(
            tenant_id=requested.tenant_id,
            invoice_id=requested.invoice_id,
            refund_id=refund_id,
            amount_minor=requested.amount_minor,
            currency=requested.currency,
            provider_name=requested.provider_name,
            external_reference=external_reference,
            metadata=derive_lineage_metadata(
                invoice_id=requested.invoice_id,
                invoice_metadata=invoice.metadata,
                event_type='refund',
                event_id=refund_id,
                idempotency_key=requested.idempotency_key,
                provider_name=requested.provider_name,
                extra={
                    **dict(requested.metadata),
                    **provider_payload,
                    'owner': 'billing.refund_orchestrator',
                    'business_id': business_id,
                    'actor_id': requested.user_id,
                    'reason': requested.reason,
                    'idempotency_key': requested.idempotency_key,
                },
            ),
        )
        refund_result.validate()
        stored_result = self._refund_store.save(refund_result, idempotency_key=requested.idempotency_key)
        refund_record = self._monetization_service.record_refund(
            tenant_id=requested.tenant_id,
            user_id=requested.user_id,
            amount_minor=requested.amount_minor,
            currency=requested.currency,
            reason=requested.reason,
        )
        posting = self._ledger_store.append(self._build_posting(result=stored_result))
        updated_invoice = _apply_refund_to_invoice(invoice, refund_id=str(stored_result.refund_id), amount_minor=int(requested.amount_minor), idempotency_key=requested.idempotency_key, provider_name=stored_result.provider_name)
        if self._metrics is not None:
            self._metrics.inc(tenant_id=requested.tenant_id, metric_name='billing_refunds_total', amount=1.0, labels={'provider': requested.provider_name, 'currency': requested.currency.upper()})
        self._project_refund_event(
            invoice=invoice,
            result=stored_result,
        )
        return updated_invoice, stored_result, refund_record, posting

    def _project_refund_event(
        self,
        *,
        invoice: CommercialInvoiceEnvelope,
        result: RefundResult,
    ) -> str | None:
        if self._refund_events is None:
            return None
        return self._refund_events.project(
            invoice=invoice,
            result=result,
        )

    def _build_posting(self, *, result: RefundResult) -> LedgerPosting:
        result.validate()
        return LedgerPosting(
            posting_id=f'refund:{result.refund_id}',
            tenant_id=result.tenant_id,
            reference_type='refund',
            reference_id=result.refund_id,
            entries=tuple(
                LedgerEntry(
                    tenant_id=result.tenant_id,
                    entry_id=f'{result.refund_id}:{side}',
                    account_code=account,
                    side=side,
                    amount_minor=result.amount_minor,
                    currency=result.currency,
                    reference_type='refund',
                    reference_id=result.refund_id,
                    booked_at=result.processed_at,
                    metadata={'invoice_id': result.invoice_id, 'provider_name': result.provider_name},
                )
                for side, account in (('debit', self._contra_revenue_account), ('credit', self._clearing_account))
            ),
            metadata={'owner': 'billing.refund_orchestrator', 'invoice_id': result.invoice_id, 'external_reference': result.external_reference},
        )

    @staticmethod
    def _extract_provider_affinity(*, invoice: CommercialInvoiceEnvelope, metadata: Mapping[str, object] | None = None) -> str | None:
        merged = {**dict(invoice.metadata), **dict(metadata or {})}
        explicit = str(merged.get('preferred_provider') or merged.get('provider_name_hint') or merged.get('provider_name') or merged.get('routed_provider') or '').strip()
        if explicit:
            return explicit
        provider_customer_id = str(merged.get('provider_customer_id') or '').strip()
        if ':' in provider_customer_id:
            candidate = provider_customer_id.split(':', 1)[0].strip()
            return candidate or None
        return None



def _applied_refund_ids(invoice: CommercialInvoiceEnvelope) -> tuple[str, ...]:
    meta = dict(invoice.metadata or {})
    raw = meta.get('applied_refund_ids') or ()
    ids = [str(value) for value in raw] if isinstance(raw, (list, tuple)) else []
    last = str(meta.get('last_refund_id') or '').strip()
    if last and last not in ids:
        ids.append(last)
    return tuple(ids)


def _refund_already_applied(invoice: CommercialInvoiceEnvelope, refund_id: object) -> bool:
    return str(refund_id) in _applied_refund_ids(invoice)


def _apply_refund_to_invoice(invoice: CommercialInvoiceEnvelope, *, refund_id: str, amount_minor: int, idempotency_key: str | None, provider_name: str) -> CommercialInvoiceEnvelope:
    if _refund_already_applied(invoice, refund_id):
        return invoice
    new_paid_minor = max(0, int(invoice.paid_minor) - int(amount_minor))
    refunded_minor = int(dict(invoice.metadata or {}).get('refunded_minor') or 0) + int(amount_minor)
    updated = replace(
        invoice,
        status=invoice.status.CREDITED if new_paid_minor == 0 else invoice.status.PARTIALLY_PAID,
        paid_minor=new_paid_minor,
        metadata=derive_lineage_metadata(
            invoice_id=invoice.invoice_id, invoice_metadata=invoice.metadata,
            event_type='refund', event_id=refund_id,
            idempotency_key=idempotency_key, provider_name=provider_name,
            extra={
                'last_refund_id': refund_id,
                'applied_refund_ids': [*_applied_refund_ids(invoice), refund_id],
                'refunded_minor': refunded_minor,
            },
        ),
    )
    updated.validate()
    return updated

__all__ = [
    'CANON_BILLING_REFUND_EVENT_SPINE_PROJECTION',
    'CANON_BILLING_REFUND_LIFECYCLE_OWNER',
    'CANON_BILLING_REFUND_ORCHESTRATOR',
    'InMemoryRefundStore',
    'RefundOrchestrator',
    'RefundRequest',
    'RefundResult',
]
