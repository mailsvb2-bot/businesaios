from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, replace
from typing import Any

from application.ontology import (
    EventFactLifecycleWriter,
    clamp_event_fact_time_ms,
    read_event_fact_rows,
    unique_initial_creation,
)
from contracts.opportunity import Opportunity, OpportunityLifecycleStatus, OpportunityNotFound
from reliability.idempotency_contract import IdempotencyStore

OPPORTUNITY_CREATED = "opportunity.created"
OPPORTUNITY_UPDATED = "opportunity.updated"
OPPORTUNITY_ARCHIVED = "opportunity.archived"
OPPORTUNITY_FACT_TYPES = frozenset({OPPORTUNITY_CREATED, OPPORTUNITY_UPDATED, OPPORTUNITY_ARCHIVED})
CANON_OPPORTUNITY_PROJECTOR = True
CANON_OPPORTUNITY_LIFECYCLE_OWNER = True


class OpportunityHistoryInvariantViolation(RuntimeError):
    pass


class OpportunityProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, opportunity_id: str | None = None) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=OPPORTUNITY_FACT_TYPES, entity_id=opportunity_id, include_provenance=True,
            source_contract=("opportunity_registry", OpportunityHistoryInvariantViolation, "opportunity source invalid"))

    def get(self, *, tenant_id: str, business_id: str, opportunity_id: str) -> Opportunity:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        return self.project(facts, tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)

    @staticmethod
    def project(facts, *, tenant_id, business_id, opportunity_id) -> Opportunity:
        if not facts:
            raise OpportunityNotFound(f"opportunity not found: {opportunity_id}")
        created = unique_initial_creation(facts, OPPORTUNITY_CREATED, violation=OpportunityHistoryInvariantViolation("opportunity history must begin with exactly one create fact"))
        payload = dict(created["payload"])
        opportunity = Opportunity(
            opportunity_id=str(opportunity_id), tenant_id=str(tenant_id), business_id=str(business_id),
            source_kind=payload.get("source_kind"), stage_key=payload.get("stage_key"),
            expected_value_minor=payload.get("expected_value_minor"), currency=payload.get("currency"),
            created_at_ms=int(created["event_time_ms"]), updated_at_ms=int(created["event_time_ms"]),
        )
        for row in facts[1:]:
            if opportunity.lifecycle_status is OpportunityLifecycleStatus.ARCHIVED:
                raise OpportunityHistoryInvariantViolation("opportunity history continues after archive")
            when = int(row["event_time_ms"])
            if row["fact_type"] == OPPORTUNITY_UPDATED:
                update = dict(row["payload"])
                next_source = update.get("source_kind", opportunity.source_kind)
                next_currency = update.get("currency", opportunity.currency)
                if opportunity.source_kind is not None and next_source != opportunity.source_kind:
                    raise OpportunityHistoryInvariantViolation("opportunity source cannot be rewritten")
                if opportunity.currency is not None and next_currency != opportunity.currency:
                    raise OpportunityHistoryInvariantViolation("opportunity currency cannot be rewritten")
                opportunity = replace(
                    opportunity,
                    source_kind=next_source,
                    stage_key=update.get("stage_key", opportunity.stage_key),
                    expected_value_minor=update.get("expected_value_minor", opportunity.expected_value_minor),
                    currency=next_currency,
                    updated_at_ms=max(opportunity.updated_at_ms, when),
                )
            elif row["fact_type"] == OPPORTUNITY_ARCHIVED:
                opportunity = replace(
                    opportunity, lifecycle_status=OpportunityLifecycleStatus.ARCHIVED,
                    updated_at_ms=max(opportunity.updated_at_ms, when), archived_at_ms=when,
                )
        return opportunity

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Opportunity, ...]:
        return tuple(self.project(rows, tenant_id=tenant_id, business_id=business_id, opportunity_id=key)
                     for key, rows in self.histories(tenant_id=tenant_id, business_id=business_id))

    def histories(self, *, tenant_id, business_id):
        groups = defaultdict(list)
        for row in self._facts(tenant_id=tenant_id, business_id=business_id):
            groups[row["entity_id"]].append(row)
        return sorted(groups.items())



    def _research_view(self, rows, *, tenant_id, business_id, opportunity_id):
        source = rows[0]["provenance"] if rows else {}
        if source.get("ingress") != "public_market_owner_qualification" or source.get("owner_confirmed") is not True:
            raise OpportunityNotFound("public_market_candidate_not_found")
        opportunity = self.project(rows, tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        if opportunity.source_kind not in {"public_repository_activity", "public_procurement_notice"} or opportunity.expected_value_minor is not None or opportunity.currency is not None:
            raise OpportunityHistoryInvariantViolation("public market opportunity source invalid")
        latest = rows[-1]
        review = latest["provenance"] if latest["provenance"].get("ingress") == "public_market_owner_review" else None
        return opportunity, {"opportunity": asdict(opportunity), "source": source, "revision": latest["fact_id"], "review": review}

    def public_market_candidates(self, *, tenant_id: str, business_id: str) -> list[dict[str, Any]]:
        # One canonical history scan; never infer commercial demand from research.
        result = []
        for identity, rows in self.histories(tenant_id=tenant_id, business_id=business_id):
            try:
                _, view = self._research_view(rows, tenant_id=tenant_id, business_id=business_id, opportunity_id=identity)
            except OpportunityNotFound:
                continue
            result.append(view)
        return sorted(result, key=lambda row: (row["opportunity"]["lifecycle_status"] == "archived",
            row["opportunity"]["stage_key"] != "research_prioritized", row["opportunity"]["opportunity_id"]))

    def public_market_candidate(self, *, tenant_id, business_id, opportunity_id):
        scope = dict(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        return self._research_view(self._facts(**scope), **scope)[1]



class OpportunityRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = OpportunityProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="opportunity")

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _payload(opportunity: Opportunity) -> dict[str, object]:
        return {
            "source_kind": opportunity.source_kind,
            "stage_key": opportunity.stage_key,
            "expected_value_minor": opportunity.expected_value_minor,
            "currency": opportunity.currency,
        }

    @staticmethod
    def _state_token(opportunity: Opportunity) -> str:
        return "|".join((
            opportunity.lifecycle_status.value, str(opportunity.updated_at_ms), opportunity.source_kind or "",
            opportunity.stage_key or "", "" if opportunity.expected_value_minor is None else str(opportunity.expected_value_minor),
            opportunity.currency or "",
        ))

    def create(self, *, tenant_id: str, business_id: str, opportunity_id: str, idempotency_key: str,
               source_kind: str | None = None, stage_key: str | None = None,
               expected_value_minor: int | None = None, currency: str | None = None,
               occurred_at_ms: int | None = None,
               event_metadata: dict[str, object] | None = None) -> Opportunity:
        when = self._time(occurred_at_ms)
        candidate = Opportunity(
            opportunity_id=opportunity_id, tenant_id=tenant_id, business_id=business_id,
            source_kind=source_kind, stage_key=stage_key, expected_value_minor=expected_value_minor,
            currency=currency, created_at_ms=when, updated_at_ms=when,
        )
        payload = self._payload(candidate)
        try:
            current = self._projector.get(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        except LookupError:
            current = None
        if current is not None and self._payload(current) != payload:
            raise ValueError("opportunity already exists with different identity metadata")
        return self._mutate(candidate, current, "create", OPPORTUNITY_CREATED, payload, idempotency_key, event_metadata)

    def _mutate(self, candidate, current, operation, fact_type, payload, idempotency_key, metadata, *, replay=False):
        scope = dict(tenant_id=candidate.tenant_id, business_id=candidate.business_id, entity_id=candidate.opportunity_id,
                     operation=operation, fact_type=fact_type, payload=payload, idempotency_key=idempotency_key, event_metadata=metadata)
        if current is not None and (replay or operation == "create" or candidate == current):
            self._writer.repair_existing(**scope)
            return current
        if current is None:
            self._writer.append_once(**scope, occurred_at_ms=candidate.created_at_ms)
        else:
            self._writer.append_transition_once(**scope, occurred_at_ms=candidate.updated_at_ms,
                                                expected_state_token=self._state_token(current))
        return self.get(tenant_id=candidate.tenant_id, business_id=candidate.business_id, opportunity_id=candidate.opportunity_id)

    def update(self, *, tenant_id: str, business_id: str, opportunity_id: str, idempotency_key: str,
               source_kind: str | None = None, stage_key: str | None = None,
               expected_value_minor: int | None = None, currency: str | None = None,
               occurred_at_ms: int | None = None,
               event_metadata: dict[str, object] | None = None) -> Opportunity:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        if current.lifecycle_status is OpportunityLifecycleStatus.ARCHIVED:
            raise ValueError("archived opportunity cannot be updated")
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        candidate = replace(
            current,
            source_kind=current.source_kind if source_kind is None else source_kind,
            stage_key=current.stage_key if stage_key is None else stage_key,
            expected_value_minor=current.expected_value_minor if expected_value_minor is None else expected_value_minor,
            currency=current.currency if currency is None else currency,
            updated_at_ms=when,
        )
        if current.source_kind is not None and candidate.source_kind != current.source_kind:
            raise ValueError("opportunity source cannot be rewritten")
        if current.currency is not None and candidate.currency != current.currency:
            raise ValueError("opportunity currency cannot be rewritten")
        payload = self._payload(candidate)
        return self._mutate(candidate, current, "update", OPPORTUNITY_UPDATED, payload, idempotency_key, event_metadata,
                            replay=payload == self._payload(current))

    def archive(self, *, tenant_id: str, business_id: str, opportunity_id: str, idempotency_key: str,
                occurred_at_ms: int | None = None,
                event_metadata: dict[str, object] | None = None) -> Opportunity:
        current = self.get(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        candidate = current if current.lifecycle_status is OpportunityLifecycleStatus.ARCHIVED else replace(
            current, lifecycle_status=OpportunityLifecycleStatus.ARCHIVED, updated_at_ms=when, archived_at_ms=when)
        return self._mutate(candidate, current, "archive", OPPORTUNITY_ARCHIVED, {}, idempotency_key, event_metadata)

    def get(self, *, tenant_id: str, business_id: str, opportunity_id: str) -> Opportunity:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Opportunity, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)

    def public_market_candidates(self, *, tenant_id: str, business_id: str) -> list[dict[str, Any]]:
        return self._projector.public_market_candidates(tenant_id=tenant_id, business_id=business_id)

    def public_market_candidate(self, *, tenant_id: str, business_id: str, opportunity_id: str) -> dict[str, Any]:
        return self._projector.public_market_candidate(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)

    def review_public_market_candidate(self, *, tenant_id, business_id, opportunity_id, actor_id, expected_revision, review_decision):
        scope = dict(tenant_id=tenant_id, business_id=business_id, opportunity_id=opportunity_id)
        rows = self._projector._facts(**scope)
        current, view = self._projector._research_view(rows, **scope)
        if review_decision not in {"prioritize", "archive"}:
            raise ValueError("market_review_decision_invalid")
        receipt = {"ingress": "public_market_owner_review", "expected_revision": expected_revision,
                   "review_decision": review_decision, "observation_id": view["source"]["observation_id"]}
        metadata = {"actor_id": actor_id, "provenance": receipt}
        operation, fact_type = ("archive", OPPORTUNITY_ARCHIVED) if review_decision == "archive" else ("update", OPPORTUNITY_UPDATED)
        key = f"market-review:{expected_revision}:{review_decision}"
        if view["review"] == receipt:
            # This also verifies exact durable actor identity before acknowledging replay.
            if not self._writer.repair_existing(tenant_id=tenant_id, business_id=business_id, entity_id=opportunity_id,
                operation=operation, fact_type=fact_type, payload={} if operation == "archive" else self._payload(current),
                idempotency_key=key, event_metadata=metadata):
                raise ValueError("market_review_receipt_conflict")
            return view
        if view["revision"] != expected_revision or current.lifecycle_status is OpportunityLifecycleStatus.ARCHIVED:
            raise ValueError("market_candidate_revision_conflict")
        if current.stage_key not in {"research_candidate", "research_prioritized"} or (operation == "update" and current.stage_key != "research_candidate"):
            raise ValueError("market_candidate_review_invalid")
        when = max(current.updated_at_ms + 1, self._time(None))
        candidate = replace(current, updated_at_ms=when, **(
            {"lifecycle_status": OpportunityLifecycleStatus.ARCHIVED, "archived_at_ms": when} if operation == "archive" else
            {"stage_key": "research_prioritized"}))
        self._mutate(candidate, current, operation, fact_type, {} if operation == "archive" else self._payload(candidate), key, metadata)
        _, saved = self._projector._research_view(self._projector._facts(**scope), **scope)
        if saved["review"] != receipt:
            raise ValueError("market_review_readback_conflict")
        return saved


__all__ = [
    "CANON_OPPORTUNITY_LIFECYCLE_OWNER",
    "CANON_OPPORTUNITY_PROJECTOR",
    "OpportunityHistoryInvariantViolation",
    "OpportunityProjector",
    "OpportunityRegistry",
]
