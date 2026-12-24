from __future__ import annotations

from typing import Any

from application.lead.facts import LEAD_ARCHIVED, LEAD_CREATED, LEAD_UPDATED
from application.lead.projector import LeadProjector
from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms
from contracts.lead import Lead, LeadLifecycleStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_LEAD_LIFECYCLE_OWNER = True


class LeadRegistry:
    """Single PII-minimal Lead lifecycle writer over the canonical EventStore."""

    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = LeadProjector(event_store)
        self._writer = EventFactLifecycleWriter(
            event_store=event_store, idempotency_store=idempotency_store,
            namespace="lead_fact", source="lead_registry", id_prefix="lead",
        )

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _state_token(lead: Lead) -> str:
        return "|".join((lead.lifecycle_status.value, str(lead.updated_at_ms), lead.source or "", lead.status or ""))

    def create(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str,
        source: str | None = None, status: str | None = None, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
        customer_id: str | None = None, conversation_id: str | None = None,
        channel: str | None = None, origin_message_id: str | None = None,
    ) -> Lead:
        when = self._time(occurred_at_ms)
        candidate = Lead(
            lead_id=lead_id, tenant_id=tenant_id, business_id=business_id,
            source=source, status=status, customer_id=customer_id,
            conversation_id=conversation_id, channel=channel, origin_message_id=origin_message_id,
            created_at_ms=when, updated_at_ms=when,
        )
        payload = {"source": candidate.source, "status": candidate.status}
        for ref_name in ("customer_id", "conversation_id", "channel", "origin_message_id"):
            if getattr(candidate, ref_name) is not None:
                payload[ref_name] = getattr(candidate, ref_name)
        try:
            current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        except LookupError:
            current = None
        if current is not None:
            if (current.source != candidate.source or current.status != candidate.status
                    or any(getattr(current, field) != getattr(candidate, field)
                           for field in ("customer_id", "conversation_id", "channel", "origin_message_id"))):
                raise ValueError("lead already exists with different identity metadata")
            self._writer.repair_existing(
                tenant_id=tenant_id, business_id=business_id, entity_id=lead_id,
                operation="create", idempotency_key=idempotency_key, fact_type=LEAD_CREATED, payload=payload,
                event_metadata=event_metadata,
            )
            return current
        self._writer.append_once(
            tenant_id=tenant_id, business_id=business_id, entity_id=lead_id,
            operation="create", idempotency_key=idempotency_key, fact_type=LEAD_CREATED,
            payload=payload, occurred_at_ms=when, event_metadata=event_metadata,
        )
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)

    def update(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str,
        source: str | None = None, status: str | None = None, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Lead:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if current.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
            raise ValueError("archived lead cannot be updated")
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        candidate = Lead(
            lead_id=current.lead_id, tenant_id=current.tenant_id, business_id=current.business_id,
            source=current.source if source is None else source,
            status=current.status if status is None else status,
            created_at_ms=current.created_at_ms, updated_at_ms=when,
        )
        if current.source is not None and candidate.source != current.source:
            raise ValueError("lead source cannot be rewritten")
        payload = {"source": candidate.source, "status": candidate.status}
        if candidate.source == current.source and candidate.status == current.status:
            self._writer.repair_existing(
                tenant_id=tenant_id, business_id=business_id, entity_id=lead_id,
                operation="update", idempotency_key=idempotency_key, fact_type=LEAD_UPDATED, payload=payload,
                event_metadata=event_metadata,
            )
            return current
        return self._append_update(current, "update", idempotency_key, payload, when, event_metadata)

    def _append_update(
        self, current: Lead, operation: str, idempotency_key: str, payload: dict[str, object], when: int,
        event_metadata: dict[str, object] | None,
    ) -> Lead:
        """The one lead.updated transition writer shared by update() and record_work()."""
        self._writer.append_transition_once(
            tenant_id=current.tenant_id, business_id=current.business_id, entity_id=current.lead_id,
            expected_state_token=self._state_token(current), operation=operation,
            idempotency_key=idempotency_key, fact_type=LEAD_UPDATED, payload=payload,
            occurred_at_ms=when, event_metadata=event_metadata,
        )
        return self._projector.get(tenant_id=current.tenant_id, business_id=current.business_id, lead_id=current.lead_id)

    def record_work(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str, actor_id: str,
        assignee: str | None = None, clear_assignee: bool = False, note: str | None = None,
        status: str | None = None, next_contact_at_ms: int | None = None, clear_next_contact: bool = False,
        occurred_at_ms: int | None = None, event_metadata: dict[str, object] | None = None,
    ) -> Lead:
        """D1: take/assign, note, stage and next contact as one lead.updated fact (single writer).

        Called only from the executor (sales_pipeline@v1 crm_* ops) after DecisionCore.
        """
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if current.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
            raise ValueError("archived lead cannot be updated")
        payload: dict[str, object] = {}
        if clear_assignee:
            payload["assignee"] = ""
        elif assignee is not None:
            payload["assignee"] = Lead(lead_id=lead_id, tenant_id=tenant_id, business_id=business_id, assignee=assignee).assignee or ""
        if status is not None:
            payload["status"] = Lead(lead_id=lead_id, tenant_id=tenant_id, business_id=business_id, status=status).status
        if clear_next_contact:
            payload["next_contact_at_ms"] = None
        elif next_contact_at_ms is not None:
            if int(next_contact_at_ms) < 0:
                raise ValueError("invalid next_contact_at_ms")
            payload["next_contact_at_ms"] = int(next_contact_at_ms)
        text = " ".join(str(note or "").split())[:500]
        if text:
            payload.update(note=text, note_by=str(actor_id)[:120])
        if not payload:
            raise ValueError("lead work change is empty")
        when = max(current.updated_at_ms + 1, self._time(occurred_at_ms))  # always advances the state token
        meta = {"actor_id": str(actor_id), **dict(event_metadata or {})}
        return self._append_update(current, "work", idempotency_key, payload, when, meta)

    def notes(self, *, tenant_id: str, business_id: str, lead_id: str, limit: int = 20) -> list[dict[str, object]]:
        return self._projector.notes(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id, limit=limit)

    def archive(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Lead:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if current.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
            self._writer.repair_existing(
                tenant_id=tenant_id, business_id=business_id, entity_id=lead_id,
                operation="archive", idempotency_key=idempotency_key, fact_type=LEAD_ARCHIVED, payload={},
                event_metadata=event_metadata,
            )
            return current
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        self._writer.append_transition_once(
            tenant_id=tenant_id, business_id=business_id, entity_id=lead_id,
            expected_state_token=self._state_token(current), operation="archive",
            idempotency_key=idempotency_key, fact_type=LEAD_ARCHIVED, payload={}, occurred_at_ms=when,
            event_metadata=event_metadata,
        )
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)

    def get(self, *, tenant_id: str, business_id: str, lead_id: str) -> Lead:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Lead, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


CRM_LEAD_OPS = frozenset({"crm_take", "crm_assign", "crm_note", "crm_stage", "crm_next"})
CRM_LEAD_STAGES = frozenset({"new", "contacted", "qualified", "offer_presented", "won", "lost", "do_not_contact"})


def parse_lead_work(op: str, arg: str, *, actor: str, members: set[str]) -> tuple[str, dict[str, Any]]:
    """D1: validate a crm_* op argument (JSON with lead_id) into record_work() keyword arguments.

    Pure: raises ValueError(reason) on bad input; the executor op is the only caller.
    """
    import json

    try:
        data = json.loads(arg or "{}")
    except ValueError:
        data = None
    lead_id = str(data.get("lead_id") or "").strip() if isinstance(data, dict) else ""
    if op not in CRM_LEAD_OPS or not lead_id:
        raise ValueError("lead_work_arg_invalid")
    change: dict[str, Any] = {}
    if op == "crm_take":
        change["assignee"] = actor
    elif op == "crm_assign":
        who = str(data.get("assignee") or "").strip()
        if who and who not in members:
            raise ValueError("assignee_not_member")
        change.update(assignee=who) if who else change.update(clear_assignee=True)
    elif op == "crm_note":
        change["note"] = str(data.get("note") or "")
    elif op == "crm_stage":
        stage = str(data.get("stage") or "").strip()
        if stage not in CRM_LEAD_STAGES:
            raise ValueError("lead_stage_unknown")
        change["status"] = stage
    else:
        at = data.get("next_contact_at_ms")
        if at in (None, ""):
            change["clear_next_contact"] = True
        elif isinstance(at, int) and not isinstance(at, bool) and at > 0:
            change["next_contact_at_ms"] = at
        else:
            raise ValueError("next_contact_invalid")
    return lead_id, change


__all__ = ["CANON_LEAD_LIFECYCLE_OWNER", "CRM_LEAD_OPS", "LeadRegistry", "parse_lead_work"]
