from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import Any

from application.lead.facts import LEAD_ARCHIVED, LEAD_CREATED, LEAD_FACT_TYPES, LEAD_UPDATED
from application.ontology import read_event_fact_rows, unique_initial_creation
from contracts.lead import Lead, LeadLifecycleStatus, LeadNotFound

CANON_LEAD_PROJECTOR = True


class LeadHistoryInvariantViolation(RuntimeError):
    pass


class LeadProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, lead_id: str | None = None) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=LEAD_FACT_TYPES, entity_id=lead_id,
            source_contract=("lead_registry", LeadHistoryInvariantViolation, "lead fact has noncanonical source"),
        )

    def get(self, *, tenant_id: str, business_id: str, lead_id: str) -> Lead:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
        return self._project(facts, tenant_id, business_id, lead_id)[0]

    @staticmethod
    def _project(facts, tenant_id, business_id, lead_id):
        if not facts:
            raise LeadNotFound(f"lead not found: {lead_id}")
        created = unique_initial_creation(facts, LEAD_CREATED, missing=LeadNotFound(f"lead not found: {lead_id}"), violation=LeadHistoryInvariantViolation("lead history must begin with exactly one create fact"))
        payload = dict(created["payload"])
        lead = Lead(
            lead_id=str(lead_id), tenant_id=str(tenant_id), business_id=str(business_id),
            source=payload.get("source"), status=payload.get("status"),
            customer_id=payload.get("customer_id"),
            conversation_id=payload.get("conversation_id"), origin_message_id=payload.get("origin_message_id"),
            channel=payload.get("channel"),
            created_at_ms=int(created["event_time_ms"]), updated_at_ms=int(created["event_time_ms"]),
        )
        stage_fact = created["fact_id"]
        through = max(int(created["event_time_ms"]), int(created["observed_at_ms"]))
        loss = ("unknown", None, stage_fact, int(created["event_time_ms"]), through)
        for row in facts[1:]:
            if lead.lifecycle_status is LeadLifecycleStatus.ARCHIVED:
                raise LeadHistoryInvariantViolation("lead history continues after archive")
            when = int(row["event_time_ms"])
            through = max(through, when, int(row["observed_at_ms"]))
            if row["fact_type"] == LEAD_UPDATED:
                update = dict(row["payload"])
                next_source = update.get("source", lead.source)
                if lead.source is not None and next_source != lead.source:
                    raise LeadHistoryInvariantViolation("lead source cannot be rewritten")
                if any(name in update and update[name] != getattr(lead, name)
                       for name in ("customer_id", "conversation_id", "channel", "origin_message_id")):
                    raise LeadHistoryInvariantViolation("commercial lead binding cannot be rewritten")
                next_status = update.get("status", lead.status)
                if next_status != lead.status:
                    if next_status == "lost":
                        prior = lead.status if lead.status in {"new", "contacted", "qualified", "offer_presented"} and stage_fact else "unknown"
                        loss = (prior, stage_fact if prior != "unknown" else None, row["fact_id"], when, through)
                    stage_fact = row["fact_id"]
                lead = replace(
                    lead, source=next_source, status=next_status,
                    assignee=update.get("assignee", lead.assignee) or None,
                    next_contact_at_ms=update.get("next_contact_at_ms", lead.next_contact_at_ms),
                    updated_at_ms=max(lead.updated_at_ms, when),
                )
            elif row["fact_type"] == LEAD_ARCHIVED:
                lead = replace(
                    lead, lifecycle_status=LeadLifecycleStatus.ARCHIVED,
                    updated_at_ms=max(lead.updated_at_ms, when), archived_at_ms=when,
                )
        return lead, loss if lead.status == "lost" else None

    def notes(self, *, tenant_id: str, business_id: str, lead_id: str, limit: int = 20) -> list[dict[str, object]]:
        """D1: owner/staff notes recorded on lead.updated facts (newest first)."""
        rows = [{"text": str(row["payload"]["note"]), "at_ms": int(row["event_time_ms"]), "by": row["payload"].get("note_by")}
                for row in self._facts(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id)
                if row["fact_type"] == LEAD_UPDATED and row["payload"].get("note")]
        return rows[::-1][: max(1, int(limit))]

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Lead, ...]:
        return tuple(lead for lead, _ in self.list_with_loss_stage(tenant_id=tenant_id, business_id=business_id))

    def list_with_loss_stage(self, *, tenant_id: str, business_id: str):
        """One scoped fact snapshot, including the last actual transition into loss."""
        grouped = defaultdict(list)
        for row in self._facts(tenant_id=tenant_id, business_id=business_id):
            grouped[str(row["entity_id"])].append(row)
        return tuple(self._project(grouped[value], tenant_id, business_id, value) for value in sorted(grouped))


__all__ = ["CANON_LEAD_PROJECTOR", "LeadHistoryInvariantViolation", "LeadProjector"]
