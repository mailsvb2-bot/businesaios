from __future__ import annotations

import json
from dataclasses import replace
from functools import wraps
from typing import Any

from application.lead.facts import LEAD_ARCHIVED, LEAD_CREATED, LEAD_UPDATED
from application.lead.projector import LeadProjector
from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms
from contracts import _required_text
from contracts.action_budget import owner_request_timezone_matches
from contracts.lead import CRM_LEAD_STAGES, CRM_NEXT_ACTIONS, CRM_TERMINAL_STAGES, Lead, LeadLifecycleStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_LEAD_LIFECYCLE_OWNER = True


def commercial_cohort_serialization(store, tenant_id, business_id, *, shared):
    return store.serialized_effect("lead-commercial-cohort:" + json.dumps([tenant_id,business_id], separators=(",", ":")), shared=shared)


def _serialized_lead_write(method):
    @wraps(method)
    def locked(self, *, tenant_id, business_id, lead_id, **kwargs):
        scope = {name: _required_text(value, name) for name, value in
                 (("tenant_id", tenant_id), ("business_id", business_id), ("lead_id", lead_id))}
        resource = "lead-mutation:" + json.dumps(list(scope.values()), separators=(",", ":"))
        with commercial_cohort_serialization(self._event_store, scope["tenant_id"], scope["business_id"], shared=True), self._event_store.serialized_effect(resource):
            return method(self, **scope, **kwargs)
    return locked


class LeadRegistry:
    """Single PII-minimal Lead lifecycle writer over the canonical EventStore."""

    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._event_store = event_store
        self._projector = LeadProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="lead")

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _state_token(lead: Lead) -> str:
        return "|".join((lead.lifecycle_status.value, str(lead.updated_at_ms), lead.source or "", lead.status or ""))

    @_serialized_lead_write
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
        payload.update({name: value for name in ("customer_id", "conversation_id", "channel", "origin_message_id")
                        if (value := getattr(candidate, name)) is not None})
        try:
            current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        except LookupError:
            current = None
        if current is not None and (current.source != candidate.source or current.status != candidate.status
                or any(getattr(current, field) != getattr(candidate, field)
                       for field in ("customer_id", "conversation_id", "channel", "origin_message_id"))):
            raise ValueError("lead already exists with different identity metadata")
        return self._persist(candidate, current, "create", LEAD_CREATED, idempotency_key, payload, when, event_metadata,
                             replay=current is not None)

    def _persist(self, candidate, current, operation, fact_type, key, payload, when, metadata, *, replay=False):
        scope = dict(tenant_id=candidate.tenant_id, business_id=candidate.business_id, entity_id=candidate.lead_id,
                     operation=operation, fact_type=fact_type, idempotency_key=key, payload=payload, event_metadata=metadata)
        if replay:
            self._writer.repair_existing(**scope)
            return current
        if current is None:
            self._writer.append_once(**scope, occurred_at_ms=when)
        else:
            self._writer.append_transition_once(**scope, expected_state_token=self._state_token(current), occurred_at_ms=when)
        return self.get(tenant_id=candidate.tenant_id, business_id=candidate.business_id, lead_id=candidate.lead_id)

    @_serialized_lead_write
    def update(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str,
        source: str | None = None, status: str | None = None, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Lead:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if current.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
            raise ValueError("archived lead cannot be updated")
        when = max(current.updated_at_ms + 1, self._time(occurred_at_ms))
        candidate = replace(current, source=current.source if source is None else source,
                            status=current.status if status is None else status, updated_at_ms=when)
        if current.source is not None and candidate.source != current.source:
            raise ValueError("lead source cannot be rewritten")
        payload = {"source": candidate.source, "status": candidate.status}
        return self._persist(candidate, current, "update", LEAD_UPDATED, idempotency_key, payload, when, event_metadata,
                             replay=candidate.source == current.source and candidate.status == current.status)

    @_serialized_lead_write
    def record_work(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str, actor_id: str,
        assignee: str | None = None, clear_assignee: bool = False, note: str | None = None,
        status: str | None = None, next_contact_at_ms: int | None = None, clear_next_contact: bool = False, expected_updated_at_ms: int | None = None,
        occurred_at_ms: int | None = None, event_metadata: dict[str, object] | None = None, next_contact_action: str | None = None, growth_review: str | None = None,
    ) -> Lead:
        """D1: take/assign, note, stage and next contact as one lead.updated fact (single writer).

        Called only from the executor (sales_pipeline@v1 crm_* ops) after DecisionCore.
        """
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        if current.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
            raise ValueError("archived lead cannot be updated")
        if expected_updated_at_ms is not None and current.updated_at_ms != expected_updated_at_ms:
            raise ValueError("lead_stage_stale")
        payload: dict[str, object] = {}
        if clear_assignee:
            payload["assignee"] = ""
        elif assignee is not None:
            payload["assignee"] = Lead(lead_id=lead_id, tenant_id=tenant_id, business_id=business_id, assignee=assignee).assignee or ""
        if status is not None:
            payload["status"] = Lead(lead_id=lead_id, tenant_id=tenant_id, business_id=business_id, status=status).status
        if next_contact_at_ms is not None and (status or current.status) in CRM_TERMINAL_STAGES:
            raise ValueError("lead_next_contact_closed")
        if clear_next_contact or status in CRM_TERMINAL_STAGES:
            payload.update(next_contact_at_ms=None, next_contact_action=None)
        elif next_contact_at_ms is not None:
            if int(next_contact_at_ms) < 0 or next_contact_action is not None and (not isinstance(next_contact_action, str) or next_contact_action not in CRM_NEXT_ACTIONS):
                raise ValueError("invalid next_contact_at_ms or action")
            payload.update(next_contact_at_ms=int(next_contact_at_ms), next_contact_action=next_contact_action)
        elif next_contact_action is not None:
            raise ValueError("next_contact_action_requires_time")
        text = " ".join(str(note or "").split())[:500]
        if text:
            payload.update(note=text, note_by=str(actor_id)[:120])
        if not payload:
            raise ValueError("lead work change is empty")
        when = max(current.updated_at_ms + 1, self._time(occurred_at_ms))  # always advances the state token
        meta = {"actor_id": str(actor_id), **dict(event_metadata or {})}
        if growth_review is not None:
            from application.decisioning.authenticated_command import durable_experiment_owner, mature_work_binding
            rows = self._projector._facts(tenant_id=tenant_id,business_id=business_id,lead_id=lead_id)
            binding = mature_work_binding(self._event_store,tenant_id,business_id,actor_id,growth_review,lead_id)
            if (not binding or not durable_experiment_owner(self._event_store,tenant_id,business_id,actor_id)
                    or not str(meta.get("decision_id","")).startswith("api-command:"+tenant_id+":") or current.status not in {"new","contacted"}
                    or self._projector._project(rows,tenant_id,business_id,lead_id)[2][1] or next_contact_action != "clarify_need"
                    or not next_contact_at_ms or next_contact_at_ms <= when or binding["plan_created_ms"] >= when
                    or any(r["provenance"].get("growth_review")==growth_review for r in rows)):
                raise ValueError("growth_review_unavailable_or_already_recorded")
            meta.update(provenance=binding,evidence_ids=[binding["generation_event_id"]])
        return self._persist(current, current, "work", LEAD_UPDATED, idempotency_key, payload, when, meta)

    def notes(self, *, tenant_id: str, business_id: str, lead_id: str, limit: int = 20) -> list[dict[str, object]]:
        return self._projector.notes(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id, limit=limit)

    @_serialized_lead_write
    def archive(
        self, *, tenant_id: str, business_id: str, lead_id: str, idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Lead:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        archived = current.lifecycle_status is LeadLifecycleStatus.ARCHIVED
        return self._persist(current, current, "archive", LEAD_ARCHIVED, idempotency_key, {},
            current.updated_at_ms if archived else max(current.updated_at_ms + 1, self._time(occurred_at_ms)), event_metadata, replay=archived)

    def get(self, *, tenant_id: str, business_id: str, lead_id: str) -> Lead:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Lead, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)

    def commercial_history(self, *, tenant_id: str, business_id: str, include_known_creation=False):
        return self._projector.commercial_history(tenant_id=tenant_id, business_id=business_id, include_known_creation=include_known_creation)

    def list_with_loss_stage(self, *, tenant_id: str, business_id: str):
        return self._projector.list_with_loss_stage(tenant_id=tenant_id, business_id=business_id)


def crm_assignable_members(store, tenant_id, business_id):
    from core.admin.roles_read_model import team_roles_snapshot
    from core.users.roles import GRANTABLE_ROLES
    return {uid: sorted(set(roles) & GRANTABLE_ROLES) for uid, roles in team_roles_snapshot(store, tenant_id=tenant_id, business_id=business_id).items() if set(roles) & GRANTABLE_ROLES}


def owner_note_text(value):
    from security.payload_redaction import PayloadRedactor
    return " ".join(value.split()) if isinstance(value, str) and 0 < len(value) <= 500 and value.strip() and PayloadRedactor().redact(value) == value else None


CRM_LEAD_OPS = frozenset({"crm_take", "crm_assign", "crm_note", "crm_stage", "crm_next"})


def parse_lead_work(op: str, arg: str, *, actor: str, members: set[str], tz: str | None = None) -> tuple[str, dict[str, Any]]:
    """D1: validate a crm_* op argument (JSON with lead_id) into record_work() keyword arguments.

    Pure: raises ValueError(reason) on bad input; the executor op is the only caller.
    """
    try:
        data = json.loads(arg or "{}")
    except ValueError:
        data = None
    lead_id = str(data.get("lead_id") or "").strip() if isinstance(data, dict) else ""
    if op not in CRM_LEAD_OPS or not lead_id:
        raise ValueError("lead_work_arg_invalid")
    change: dict[str, Any] = {}
    if "expected_updated_at_ms" in data:
        revision = data["expected_updated_at_ms"]
        if type(revision) is not int or revision < 0:
            raise ValueError("lead_stage_revision_invalid")
        change["expected_updated_at_ms"] = revision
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
        if "local_start" in data:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            from application.business_flows.sales import local_to_utc

            if not owner_request_timezone_matches(data, tz):
                raise ValueError("lead_next_timezone_changed")
            local = data["local_start"]
            if (local is not None and not isinstance(local, str) or "next_contact_at_ms" in data
                    or local is None and data.get("next_contact_action") is not None):
                raise ValueError("next_datetime_invalid")
            at = None if local is None else int(local_to_utc(datetime.strptime(local, "%Y-%m-%dT%H:%M"), ZoneInfo(tz)).timestamp() * 1000)
        if at in (None, ""):
            change["clear_next_contact"] = True
        elif isinstance(at, int) and not isinstance(at, bool) and at > 0:
            change["next_contact_at_ms"] = at
            change["next_contact_action"] = data.get("next_contact_action", "review")
        else:
            raise ValueError("next_contact_invalid")
    return lead_id, change


__all__ = ["CANON_LEAD_LIFECYCLE_OWNER", "CRM_LEAD_OPS", "LeadRegistry", "parse_lead_work"]
