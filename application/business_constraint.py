from __future__ import annotations

from dataclasses import replace
from typing import Any

from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms, read_event_fact_rows
from application.ontology.event_fact_lifecycle import unique_initial_creation
from contracts.business_constraints import (
    BUSINESS_CONSTRAINT_SCHEMA_VERSION,
    BusinessConstraint,
    BusinessConstraintNotFound,
    ConstraintComparison,
    ConstraintLifecycleStatus,
    ConstraintSeverity,
)
from reliability.idempotency_contract import IdempotencyStore

CONSTRAINT_CREATED = "constraint.created"
CONSTRAINT_UPDATED = "constraint.updated"
CONSTRAINT_ARCHIVED = "constraint.archived"
CONSTRAINT_FACT_TYPES = frozenset({CONSTRAINT_CREATED, CONSTRAINT_UPDATED, CONSTRAINT_ARCHIVED})
CANON_BUSINESS_CONSTRAINT_PROJECTOR = True
CANON_BUSINESS_CONSTRAINT_LIFECYCLE_OWNER = True


class BusinessConstraintHistoryInvariantViolation(RuntimeError):
    pass


class BusinessConstraintProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(self, *, tenant_id: str, business_id: str, constraint_id: str | None = None) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=CONSTRAINT_FACT_TYPES, entity_id=constraint_id,
        )

    @staticmethod
    def _assert_schema(payload: dict[str, object]) -> None:
        value = payload.get("schema_version")
        if isinstance(value, bool) or value != BUSINESS_CONSTRAINT_SCHEMA_VERSION:
            raise BusinessConstraintHistoryInvariantViolation("business constraint history has unsupported schema_version")

    def get(self, *, tenant_id: str, business_id: str, constraint_id: str) -> BusinessConstraint:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id)
        if not facts:
            raise BusinessConstraintNotFound(f"business constraint not found: {constraint_id}")
        created = unique_initial_creation(facts, CONSTRAINT_CREATED, violation=BusinessConstraintHistoryInvariantViolation("business constraint history must begin with exactly one create fact"))
        payload = dict(created["payload"])
        self._assert_schema(payload)
        constraint = BusinessConstraint(
            constraint_id=str(constraint_id),
            tenant_id=str(tenant_id),
            business_id=str(business_id),
            constraint_kind=payload.get("constraint_kind"),
            severity=payload.get("severity", ConstraintSeverity.HARD.value),
            subject_type=payload.get("subject_type"),
            subject_id=payload.get("subject_id"),
            state_key=payload.get("state_key"),
            schema_version=payload.get("schema_version"),
            comparison=payload.get("comparison"),
            threshold=payload.get("threshold"),
            created_at_ms=int(created["event_time_ms"]),
            updated_at_ms=int(created["event_time_ms"]),
        )
        for row in facts[1:]:
            if constraint.lifecycle_status is ConstraintLifecycleStatus.ARCHIVED:
                raise BusinessConstraintHistoryInvariantViolation("business constraint history continues after archive")
            when = int(row["event_time_ms"])
            update = dict(row["payload"])
            self._assert_schema(update)
            if row["fact_type"] == CONSTRAINT_UPDATED:
                if update.get("constraint_kind", constraint.constraint_kind) != constraint.constraint_kind:
                    raise BusinessConstraintHistoryInvariantViolation("business constraint kind cannot be rewritten")
                if update.get("subject_type", constraint.subject_type) != constraint.subject_type:
                    raise BusinessConstraintHistoryInvariantViolation("business constraint subject type cannot be rewritten")
                if update.get("subject_id", constraint.subject_id) != constraint.subject_id:
                    raise BusinessConstraintHistoryInvariantViolation("business constraint subject id cannot be rewritten")
                expected_comparison = None if constraint.comparison is None else constraint.comparison.value
                if update.get("comparison", expected_comparison) != expected_comparison:
                    raise BusinessConstraintHistoryInvariantViolation("business constraint comparison cannot be rewritten")
                if update.get("threshold", constraint.threshold) != constraint.threshold:
                    raise BusinessConstraintHistoryInvariantViolation("business constraint threshold cannot be rewritten")
                constraint = replace(
                    constraint,
                    severity=update.get("severity", constraint.severity),
                    state_key=update.get("state_key", constraint.state_key),
                    updated_at_ms=max(constraint.updated_at_ms, when),
                )
            elif row["fact_type"] == CONSTRAINT_ARCHIVED:
                constraint = replace(
                    constraint,
                    lifecycle_status=ConstraintLifecycleStatus.ARCHIVED,
                    updated_at_ms=max(constraint.updated_at_ms, when),
                    archived_at_ms=when,
                )
        return constraint

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[BusinessConstraint, ...]:
        ids = sorted({str(row["entity_id"]) for row in self._facts(tenant_id=tenant_id, business_id=business_id)})
        return tuple(self.get(tenant_id=tenant_id, business_id=business_id, constraint_id=value) for value in ids)


class BusinessConstraintRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = BusinessConstraintProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="business-constraint")

    _time = staticmethod(clamp_event_fact_time_ms)

    @staticmethod
    def _payload(constraint: BusinessConstraint) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": constraint.schema_version,
            "constraint_kind": constraint.constraint_kind,
            "severity": constraint.severity.value,
            "subject_type": constraint.subject_type,
            "subject_id": constraint.subject_id,
            "state_key": constraint.state_key,
        }
        if constraint.comparison is not None:
            payload["comparison"] = constraint.comparison.value
            payload["threshold"] = constraint.threshold
        return payload

    @staticmethod
    def _state_token(constraint: BusinessConstraint) -> str:
        return "|".join(
            (
                constraint.lifecycle_status.value,
                str(constraint.updated_at_ms),
                str(constraint.schema_version),
                constraint.constraint_kind,
                constraint.severity.value,
                constraint.subject_type or "",
                constraint.subject_id or "",
                constraint.state_key or "",
                "" if constraint.comparison is None else constraint.comparison.value,
                "" if constraint.threshold is None else str(constraint.threshold),
            )
        )

    def create(
        self,
        *,
        tenant_id: str,
        business_id: str,
        constraint_id: str,
        idempotency_key: str,
        constraint_kind: str,
        severity: ConstraintSeverity | str = ConstraintSeverity.HARD,
        subject_type: str | None = None,
        subject_id: str | None = None,
        state_key: str | None = None,
        comparison: ConstraintComparison | str | None = None,
        threshold: float | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> BusinessConstraint:
        when = self._time(occurred_at_ms)
        candidate = BusinessConstraint(
            constraint_id=constraint_id,
            tenant_id=tenant_id,
            business_id=business_id,
            constraint_kind=constraint_kind,
            severity=severity,
            subject_type=subject_type,
            subject_id=subject_id,
            state_key=state_key,
            comparison=comparison,
            threshold=threshold,
            created_at_ms=when,
            updated_at_ms=when,
        )
        payload = self._payload(candidate)
        replay = self._writer.find_existing_for_key(
            tenant_id=tenant_id,
            business_id=business_id,
            entity_id=constraint_id,
            operation="create",
            idempotency_key=idempotency_key,
            fact_type=CONSTRAINT_CREATED,
            event_metadata=event_metadata,
        )
        if replay is not None:
            persisted = dict(dict(replay.get("payload") or {}).get("payload") or {})
            if persisted != payload:
                raise ValueError(
                    "constraint create idempotency key was already used with different constraint data"
                )
            return self._projector.get(
                tenant_id=tenant_id,
                business_id=business_id,
                constraint_id=constraint_id,
            )
        return self._writer.record_initial_entity(
            read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id),
            missing=LookupError, immutable_payload=self._payload, mismatch="business constraint already exists with different identity metadata",
            tenant_id=tenant_id, business_id=business_id, entity_id=constraint_id, operation="create",
            idempotency_key=idempotency_key, fact_type=CONSTRAINT_CREATED, payload=payload, occurred_at_ms=when, event_metadata=event_metadata,
        )

    def update(
        self,
        *,
        tenant_id: str,
        business_id: str,
        constraint_id: str,
        idempotency_key: str,
        severity: ConstraintSeverity | str | None = None,
        state_key: str | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> BusinessConstraint:
        current = self._projector.get(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id)
        when = max(current.updated_at_ms, self._time(occurred_at_ms))
        candidate = replace(
            current,
            severity=current.severity if severity is None else ConstraintSeverity(severity),
            state_key=current.state_key if state_key is None else state_key,
            updated_at_ms=when,
        )
        replay = self._writer.find_existing_for_key(
            tenant_id=tenant_id,
            business_id=business_id,
            entity_id=constraint_id,
            operation="update",
            idempotency_key=idempotency_key,
            fact_type=CONSTRAINT_UPDATED,
            event_metadata=event_metadata,
        )
        if replay is not None:
            persisted = dict(dict(replay.get("payload") or {}).get("payload") or {})
            if severity is not None and persisted.get("severity") != candidate.severity.value:
                raise ValueError(
                    "constraint update idempotency key was already used with different constraint data"
                )
            if state_key is not None and persisted.get("state_key") != candidate.state_key:
                raise ValueError(
                    "constraint update idempotency key was already used with different constraint data"
                )
            return current
        if current.lifecycle_status is ConstraintLifecycleStatus.ARCHIVED:
            raise ValueError("archived business constraint cannot be updated")
        payload = self._payload(candidate)
        return self._writer.transition_entity(
            current=current, read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id),
            replay=payload == self._payload(current), transition=lambda: (self._state_token(current), when),
            tenant_id=tenant_id, business_id=business_id, entity_id=constraint_id, operation="update",
            idempotency_key=idempotency_key, fact_type=CONSTRAINT_UPDATED, payload=payload, event_metadata=event_metadata,
        )

    def archive(
        self,
        *,
        tenant_id: str,
        business_id: str,
        constraint_id: str,
        idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> BusinessConstraint:
        read = lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id)  # noqa: E731
        current = read()
        return self._writer.transition_entity(
            current=current, read=read, replay=current.lifecycle_status is ConstraintLifecycleStatus.ARCHIVED,
            transition=lambda: (self._state_token(current), max(current.updated_at_ms, self._time(occurred_at_ms))),
            tenant_id=tenant_id, business_id=business_id, entity_id=constraint_id, operation="archive",
            idempotency_key=idempotency_key, fact_type=CONSTRAINT_ARCHIVED, payload={"schema_version": BUSINESS_CONSTRAINT_SCHEMA_VERSION},
            event_metadata=event_metadata,
        )

    def get(self, *, tenant_id: str, business_id: str, constraint_id: str) -> BusinessConstraint:
        return self._projector.get(tenant_id=tenant_id, business_id=business_id, constraint_id=constraint_id)

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[BusinessConstraint, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


__all__ = [
    "CANON_BUSINESS_CONSTRAINT_LIFECYCLE_OWNER",
    "CANON_BUSINESS_CONSTRAINT_PROJECTOR",
    "CONSTRAINT_FACT_TYPES",
    "BusinessConstraintHistoryInvariantViolation",
    "BusinessConstraintProjector",
    "BusinessConstraintRegistry",
]
