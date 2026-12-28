from __future__ import annotations

import hashlib
import time
from typing import Any

from contracts.event_store import BUSINESS_FACT_EVENT_TYPE, BusinessFactV1
from reliability.idempotency_contract import IdempotencyResolution, IdempotencyState, IdempotencyStore
from reliability.idempotency_scope import build_idempotency_key

CANON_ONTOLOGY_EVENT_FACT_MUTATION = True
_EVENT_METADATA_FIELDS = frozenset({"actor_id", "agent_id", "decision_id", "correlation_id", "causation_id", "recorded_at_ms", "evidence_ids", "provenance", "supersedes_fact_id"})


def _event_metadata(value: dict[str, object] | None) -> dict[str, Any]:
    metadata: dict[str, Any] = dict(value or {})
    unknown = sorted(set(metadata) - _EVENT_METADATA_FIELDS)
    if unknown:
        raise ValueError(f"unsupported canonical event metadata: {', '.join(unknown)}")
    if "evidence_ids" in metadata:
        raw = metadata["evidence_ids"]
        if raw is None:
            items: tuple[object, ...] = ()
        elif isinstance(raw, str):
            items = (raw,)
        else:
            try:
                items = tuple(raw)
            except TypeError as exc:
                raise ValueError("evidence_ids must be iterable") from exc
        metadata["evidence_ids"] = tuple(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))
    return metadata


def unique_initial_creation(facts, fact_type, *, violation, missing=None, require_first=True):
    """Strict ontology owners require a single creation at the first durable fact."""
    created = [row for row in facts if row["fact_type"] == fact_type]
    if not created and missing is not None:
        raise missing
    if len(created) != 1 or (require_first and facts[0] is not created[0]):
        raise violation
    return created[0]


def canonical_event_metadata(value: dict[str, object] | None) -> dict[str, Any]:
    return _event_metadata(value)


def assert_canonical_event_metadata(
    event: dict[str, Any],
    expected: dict[str, object] | None,
) -> None:
    metadata = _event_metadata(expected)
    envelope = dict(event.get("payload") or {})
    actual = {
        "decision_id": event.get("decision_id"),
        "correlation_id": event.get("correlation_id"),
        **{
            name: envelope.get(name)
            for name in (
                "actor_id",
                "agent_id",
                "causation_id",
                "recorded_at_ms",
                "supersedes_fact_id",
            )
        },
        "evidence_ids": tuple(envelope.get("evidence_ids") or ()),
        "provenance": dict(envelope.get("provenance") or {}),
    }
    if any(actual[name] != value for name, value in metadata.items()):
        raise ValueError("canonical event metadata conflicts with durable fact")


def business_fact_from_event(event: dict[str, Any]) -> BusinessFactV1:
    envelope = dict(event.get("payload") or {})
    if (
        str(event.get("event_type") or "") != BUSINESS_FACT_EVENT_TYPE
        or int(envelope.get("schema_version") or 0) != 1
    ):
        raise ValueError("durable event is not BusinessFactV1")
    def optional(value: object) -> str | None:
        return None if value in (None, "") else str(value)

    return BusinessFactV1(
        fact_id=str(event.get("event_id") or ""),
        tenant_id=str(event.get("tenant_id") or ""),
        business_id=str(envelope.get("business_id") or ""),
        fact_type=str(envelope.get("fact_type") or ""),
        entity_id=str(envelope.get("entity_id") or ""),
        event_time_ms=int(envelope.get("event_time_ms") or 0),
        observed_at_ms=int(envelope.get("observed_at_ms") or 0),
        recorded_at_ms=int(envelope.get("recorded_at_ms") or 0),
        source=str(event.get("source") or ""),
        payload=dict(envelope.get("payload") or {}),
        provenance=dict(envelope.get("provenance") or {}),
        supersedes_fact_id=optional(envelope.get("supersedes_fact_id")),
        decision_id=optional(event.get("decision_id")),
        correlation_id=optional(event.get("correlation_id")),
        actor_id=optional(envelope.get("actor_id")),
        agent_id=optional(envelope.get("agent_id")),
        causation_id=optional(envelope.get("causation_id")),
        evidence_ids=tuple(envelope.get("evidence_ids") or ()),
    )


def clamp_event_fact_time_ms(value: int | None = None) -> int:
    """Existing clamping semantics for registry-supplied event timestamps."""
    return int(time.time() * 1000) if value is None else max(0, int(value))


def nonnegative_event_fact_time_ms(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a non-negative integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a non-negative integer") from exc
    if normalized < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return normalized


def require_event_fact_time_ms(value: int | None, *, error_message: str) -> int:
    """Strict registries retain their own negative-time rejection vocabulary."""
    when = int(time.time() * 1000) if value is None else int(value)
    if when < 0:
        raise ValueError(error_message)
    return when


def read_event_fact_rows(
    event_store: Any, *, tenant_id: str, business_id: str,
    fact_types: frozenset[str] | None, entity_id: str | None = None,
    source_contract: tuple[str, type[Exception], str] | None = None,
    include_provenance: bool = False, include_evidence: bool = False,
    order_by_append: bool = False, validate_source_across_entities: bool = False,
    include_payload: bool = True, include_correlation_id: bool = False, include_recorded: bool = False, include_command: bool = False,
    fact_type_prefix: str | None = None, normalize_tenant_scope: bool = True, include_explicit_times: bool = False,
) -> list[dict[str, Any]]:
    """Shared, read-only durable fact chronology; domain projectors own meaning and vocabulary.

    Read all durable append order: logical state revisions may be ahead of the
    wall clock. Timestamp projectors still sort by chronology, and analytics
    must apply their own observed/recorded cutoffs. Some strict registries reject a noncanonical source anywhere in their business
    scope before entity selection. Preserve those existing history invariants.
    """
    if (fact_types is None) == (fact_type_prefix is None) or fact_type_prefix == "":
        raise ValueError("exactly one event fact type selector is required")
    rows: list[dict[str, Any]] = []
    for append_order, event in enumerate(event_store.iter_events(
        tenant_id=str(tenant_id) if normalize_tenant_scope else tenant_id,
        start_ms=0, end_ms=2**63 - 1, event_type=BUSINESS_FACT_EVENT_TYPE, after_append_seq=0,
    )):
        envelope = dict(event.get("payload") or {})
        if str(envelope.get("business_id") or "") != str(business_id):
            continue
        fact_type = str(envelope.get("fact_type") or "")
        if fact_type_prefix is not None and not fact_type.startswith(fact_type_prefix):
            continue
        actual_id = str(envelope.get("entity_id") or "")
        if fact_type_prefix is None and fact_type not in (fact_types or ()):
            continue
        if not validate_source_across_entities and entity_id is not None and actual_id != str(entity_id):
            continue
        if source_contract is not None and str(event.get("source") or "") != source_contract[0]:
            raise source_contract[1](source_contract[2])
        if validate_source_across_entities and entity_id is not None and actual_id != str(entity_id):
            continue
        rows.append({
            "fact_id": str(event.get("event_id") or ""), "fact_type": fact_type, "entity_id": actual_id,
            "event_time_ms": int(envelope.get("event_time_ms") or event.get("timestamp_ms") or 0),
            **({} if order_by_append else {"observed_at_ms": int(envelope.get("observed_at_ms") or event.get("timestamp_ms") or 0)}),
            "append_order": append_order,
            **({"recorded_at_ms": int(envelope.get("recorded_at_ms") or 0)} if include_recorded else {}),
            **({"explicit_times": all(type(envelope.get(k)) is int and envelope[k] > 0 for k in ("event_time_ms", "observed_at_ms", "recorded_at_ms"))} if include_explicit_times else {}),
            **({"payload": dict(envelope.get("payload") or {})} if include_payload else {}),
            **({"provenance": dict(envelope.get("provenance") or {})} if include_provenance else {}),
            **({"source": str(event.get("source") or ""), "evidence_ids": tuple(envelope.get("evidence_ids") or ())} if include_evidence else {}),
            **({"correlation_id": event.get("correlation_id")} if include_correlation_id else {}),
            **({"actor_id":envelope.get("actor_id"), "decision_id":event.get("decision_id")} if include_command else {}),
        })
    if order_by_append:
        rows.sort(key=lambda row: (row["append_order"], row["fact_id"]))
    else:
        rows.sort(key=lambda row: (row["event_time_ms"], row["observed_at_ms"], row["append_order"], row["fact_id"]))
    return rows


class EventFactLifecycleWriter:
    """Shared durable mutation primitive for canonical ontology entities.

    It owns no entity semantics and no storage. It only guarantees that one
    semantic mutation maps to one BusinessFactV1 plus one idempotency claim.
    """
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore,
                 namespace: str = "", source: str = "", id_prefix: str = "", registry_entity: str = "") -> None:
        # Regular ontology registries share the historical identity convention.
        # Exceptional owners must continue to declare their exact coordinates.
        if registry_entity:
            if namespace or source or id_prefix or not registry_entity.replace("-", "").isalpha():
                raise ValueError("ambiguous ontology mutation identity")
            base = registry_entity.replace("-", "_")
            namespace, source, id_prefix = f"{base}_fact", f"{base}_registry", registry_entity
        self._events = event_store
        self._claims = idempotency_store
        self._namespace = str(namespace).strip()
        self._source = str(source).strip()
        self._id_prefix = str(id_prefix).strip()
        if not all((self._namespace, self._source, self._id_prefix)):
            raise ValueError("ontology mutation identity is required")

    @staticmethod
    def plan_event(*, fact_id: str, tenant_id: str, business_id: str, entity_id: str, fact_type: str,
                   source: str, payload: dict[str, object], occurred_at_ms: int,
                   observed_at_ms: int | None = None, event_metadata: dict[str, object] | None = None) -> dict[str, Any]:
        """Construct the canonical fact without I/O, including historical import drafts.

        Explicit historical IDs preserve already imported event identity. The offline
        importer retains its existing atomic batch reservation and durable readback;
        ordinary writes still use append_once and its canonical idempotency claim.
        """
        observed = int(occurred_at_ms if observed_at_ms is None else observed_at_ms)
        return BusinessFactV1(fact_id=fact_id, tenant_id=str(tenant_id), business_id=str(business_id),
            fact_type=str(fact_type), entity_id=str(entity_id), event_time_ms=int(occurred_at_ms),
            observed_at_ms=observed, source=source, payload=dict(payload), **_event_metadata(event_metadata)).as_event()

    def _scope(self, *, tenant_id: str, business_id: str, entity_id: str, operation: str, idempotency_key: str, payload: dict[str, object]):
        key = str(idempotency_key or "").strip()
        if not key:
            raise ValueError("idempotency_key is required")
        scope = build_idempotency_key(tenant_id=str(tenant_id), namespace=self._namespace, operation=str(operation), key=key, semantic_scope={"business_id": str(business_id), "entity_id": str(entity_id), "payload": dict(payload)})
        raw = "\0".join((str(tenant_id), str(business_id), str(entity_id), str(operation), key, str(scope.scope_hash))).encode("utf-8")
        return key, scope, f"{self._id_prefix}:{hashlib.sha256(raw).hexdigest()}"

    def fact_id_for(
        self,
        *,
        tenant_id: str,
        business_id: str,
        entity_id: str,
        operation: str,
        idempotency_key: str,
        payload: dict[str, object],
    ) -> str:
        return self._scope(
            tenant_id=tenant_id,
            business_id=business_id,
            entity_id=entity_id,
            operation=operation,
            idempotency_key=idempotency_key,
            payload=payload,
        )[2]

    def _find(self, *, tenant_id: str, fact_id: str) -> dict[str, Any] | None:
        # Identity readback must include a durable logical revision beyond wall-clock now.
        for event in self._events.iter_events(tenant_id=str(tenant_id), start_ms=0, end_ms=2**63 - 1, event_type=BUSINESS_FACT_EVENT_TYPE):
            if str(event.get("event_id") or "") == str(fact_id):
                return dict(event)
        return None

    def _assert_match(self, event: dict[str, Any], *, business_id: str, entity_id: str, fact_type: str, payload: dict[str, object], event_metadata: dict[str, object] | None = None) -> None:
        envelope = dict(event.get("payload") or {})
        if not (str(event.get("source") or "") == self._source and str(envelope.get("business_id") or "") == str(business_id) and str(envelope.get("fact_type") or "") == str(fact_type) and str(envelope.get("entity_id") or "") == str(entity_id) and dict(envelope.get("payload") or {}) == dict(payload)):
            raise ValueError("ontology durable fact conflicts with requested mutation")
        try:
            assert_canonical_event_metadata(event, event_metadata)
        except ValueError as exc:
            raise ValueError("ontology durable fact conflicts with requested event metadata") from exc

    def repair_existing(self, *, tenant_id: str, business_id: str, entity_id: str, operation: str, idempotency_key: str, fact_type: str, payload: dict[str, object], event_metadata: dict[str, object] | None = None) -> bool:
        _, scope, fact_id = self._scope(tenant_id=tenant_id, business_id=business_id, entity_id=entity_id, operation=operation, idempotency_key=idempotency_key, payload=payload)
        event = self._find(tenant_id=tenant_id, fact_id=fact_id)
        if event is None:
            return False
        self._assert_match(event, business_id=business_id, entity_id=entity_id, fact_type=fact_type, payload=payload, event_metadata=event_metadata)
        owner_id = f"ontology-fact:{fact_id}"
        record = self._claims.get(key=scope)
        if record is None:
            raise RuntimeError("ontology durable fact has no idempotency claim")
        if not record.idempotency_key.same_scope(scope):
            raise RuntimeError("ontology durable fact idempotency scope mismatch")
        if record.state is IdempotencyState.COMPLETED:
            if record.result_ref != fact_id or record.result_digest not in {None, str(scope.scope_hash)}:
                raise RuntimeError("ontology completed claim conflicts with durable fact")
            return True
        if record.state is IdempotencyState.FAILED:
            raise RuntimeError("ontology durable fact has terminal failed idempotency claim")
        if str(record.owner_id or "") != owner_id:
            raise RuntimeError("ontology durable fact idempotency owner mismatch")
        if not record.has_live_lease():
            decision = self._claims.reserve(key=scope, owner_id=owner_id, lease_ttl_seconds=300)
            if decision.resolution is IdempotencyResolution.REPLAY_COMPLETED:
                if decision.replay_result_ref != fact_id:
                    raise RuntimeError("ontology replay claim points to a different fact")
                return True
            if decision.resolution is not IdempotencyResolution.ACCEPTED:
                raise RuntimeError(f"ontology recovery rejected: {decision.resolution.value}")
        self._claims.mark_completed(key=scope, owner_id=owner_id, result_ref=fact_id, result_digest=str(scope.scope_hash))
        return True

    def find_existing_for_key(
        self,
        *,
        tenant_id: str,
        business_id: str,
        entity_id: str,
        operation: str,
        idempotency_key: str,
        fact_type: str,
        event_metadata: dict[str, object] | None = None,
    ) -> dict[str, Any] | None:
        """Find and repair the durable fact already owned by one user idempotency key.

        The lookup derives the historical fact id from each persisted payload, so
        callers can resolve a replay even after the entity state has advanced and
        can no longer reconstruct the original post-transition payload.
        """
        metadata = _event_metadata(event_metadata)
        matched: dict[str, Any] | None = None
        for raw_event in self._events.iter_events(
            tenant_id=str(tenant_id),
            start_ms=0,
            event_type=BUSINESS_FACT_EVENT_TYPE,
        ):
            event = dict(raw_event)
            envelope = dict(event.get("payload") or {})
            if str(event.get("source") or "") != self._source:
                continue
            if str(envelope.get("business_id") or "") != str(business_id):
                continue
            if str(envelope.get("entity_id") or "") != str(entity_id):
                continue
            if str(envelope.get("fact_type") or "") != str(fact_type):
                continue
            payload = dict(envelope.get("payload") or {})
            _, _, expected_fact_id = self._scope(
                tenant_id=tenant_id,
                business_id=business_id,
                entity_id=entity_id,
                operation=operation,
                idempotency_key=idempotency_key,
                payload=payload,
            )
            if str(event.get("event_id") or "") != expected_fact_id:
                continue
            if matched is not None:
                raise RuntimeError("multiple ontology durable facts match one idempotency key")
            self._assert_match(
                event,
                business_id=business_id,
                entity_id=entity_id,
                fact_type=fact_type,
                payload=payload,
                event_metadata=metadata,
            )
            self.repair_existing(
                tenant_id=tenant_id,
                business_id=business_id,
                entity_id=entity_id,
                operation=operation,
                idempotency_key=idempotency_key,
                fact_type=fact_type,
                payload=payload,
                event_metadata=metadata,
            )
            matched = event
        return matched

    def append_transition_once(self, *, tenant_id: str, business_id: str, entity_id: str, expected_state_token: str, operation: str, idempotency_key: str, fact_type: str, payload: dict[str, object], occurred_at_ms: int, observed_at_ms: int | None = None, event_metadata: dict[str, object] | None = None) -> str:
        state_token = str(expected_state_token or "").strip()
        if not state_token:
            raise ValueError("expected_state_token is required")
        user_key = str(idempotency_key or "").strip()
        if not user_key:
            raise ValueError("idempotency_key is required")
        guard = build_idempotency_key(tenant_id=str(tenant_id), namespace=f"{self._namespace}.transition", operation="state_transition", key=f"{business_id}:{entity_id}:{state_token}", semantic_scope={"business_id": str(business_id), "entity_id": str(entity_id), "expected_state_token": state_token, "operation": str(operation), "idempotency_key": user_key, "fact_type": str(fact_type), "payload": dict(payload)})
        owner_id = f"ontology-transition:{self._id_prefix}:{guard.scope_hash}"
        decision = self._claims.reserve(key=guard, owner_id=owner_id, lease_ttl_seconds=300)
        if decision.resolution is IdempotencyResolution.REPLAY_COMPLETED:
            fact_id = self.append_once(tenant_id=tenant_id, business_id=business_id, entity_id=entity_id, operation=operation, idempotency_key=user_key, fact_type=fact_type, payload=payload, occurred_at_ms=occurred_at_ms, observed_at_ms=observed_at_ms, event_metadata=event_metadata)
            if decision.replay_result_ref not in {None, fact_id}:
                raise RuntimeError("ontology transition guard points to a different durable fact")
            return fact_id
        if decision.resolution is not IdempotencyResolution.ACCEPTED:
            raise RuntimeError(f"ontology transition rejected: {decision.resolution.value}")
        fact_id = self.append_once(tenant_id=tenant_id, business_id=business_id, entity_id=entity_id, operation=operation, idempotency_key=user_key, fact_type=fact_type, payload=payload, occurred_at_ms=occurred_at_ms, observed_at_ms=observed_at_ms, event_metadata=event_metadata)
        self._claims.mark_completed(key=guard, owner_id=owner_id, result_ref=fact_id, result_digest=str(guard.scope_hash))
        return fact_id

    def append_initial_or_repair(self, *, existing: bool, occurred_at_ms: int,
                                 missing_repair_error: ValueError | None = None, **scope: Any) -> None:
        """Initial lifecycle writes never create another fact for an existing entity."""
        if existing:
            repaired = self.repair_existing(**scope)
            if not repaired and missing_repair_error is not None:
                raise missing_repair_error
        else:
            self.append_once(**scope, occurred_at_ms=occurred_at_ms)

    def record_initial_entity(self, *, read, missing, immutable_payload, mismatch, payload, occurred_at_ms, **scope):
        """Share immutable initial-record replay and durable readback; entity validation stays with its owner."""
        try:
            current = read()
        except missing:
            current = None
        if current is not None and immutable_payload(current) != payload:
            raise ValueError(mismatch)
        when = occurred_at_ms() if current is None and callable(occurred_at_ms) else occurred_at_ms
        self.append_initial_or_repair(existing=current is not None, payload=payload, occurred_at_ms=when, **scope)
        return current if current is not None else read()

    def transition_entity(self, *, current, read, replay, transition, missing_repair_error=None, **scope):
        """Repair the existing mutation or append its state-bound transition, without computing a new clock on replay."""
        if replay:
            if not self.repair_existing(**scope) and missing_repair_error is not None:
                raise missing_repair_error
            return current
        token, occurred_at_ms = transition()
        self.append_transition_once(expected_state_token=token, occurred_at_ms=occurred_at_ms, **scope)
        return read()

    def append_once(self, *, tenant_id: str, business_id: str, entity_id: str, operation: str, idempotency_key: str, fact_type: str, payload: dict[str, object], occurred_at_ms: int, observed_at_ms: int | None = None, event_metadata: dict[str, object] | None = None) -> str:
        metadata = _event_metadata(event_metadata)
        _, scope, fact_id = self._scope(tenant_id=tenant_id, business_id=business_id, entity_id=entity_id, operation=operation, idempotency_key=idempotency_key, payload=payload)
        if self.repair_existing(tenant_id=tenant_id, business_id=business_id, entity_id=entity_id, operation=operation, idempotency_key=idempotency_key, fact_type=fact_type, payload=payload, event_metadata=metadata):
            return fact_id
        owner_id = f"ontology-fact:{fact_id}"
        decision = self._claims.reserve(key=scope, owner_id=owner_id, lease_ttl_seconds=300)
        if decision.resolution is IdempotencyResolution.REPLAY_COMPLETED:
            raise RuntimeError("ontology idempotency claim completed without durable fact")
        if decision.resolution is not IdempotencyResolution.ACCEPTED:
            raise RuntimeError(f"ontology mutation rejected: {decision.resolution.value}")
        event = self.plan_event(fact_id=fact_id, tenant_id=tenant_id, business_id=business_id, entity_id=entity_id,
            fact_type=fact_type, source=self._source, payload=payload, occurred_at_ms=occurred_at_ms,
            observed_at_ms=observed_at_ms, event_metadata=metadata)
        try:
            self._events.append_event(event)
        except Exception:
            durable = self._find(tenant_id=tenant_id, fact_id=fact_id)
            if durable is None:
                raise
            self._assert_match(durable, business_id=business_id, entity_id=entity_id, fact_type=fact_type, payload=payload, event_metadata=metadata)
        durable = self._find(tenant_id=tenant_id, fact_id=fact_id)
        if durable is None:
            raise RuntimeError("ontology EventStore append did not become durable")
        self._assert_match(durable, business_id=business_id, entity_id=entity_id, fact_type=fact_type, payload=payload, event_metadata=metadata)
        self._claims.mark_completed(key=scope, owner_id=owner_id, result_ref=fact_id, result_digest=str(scope.scope_hash))
        return fact_id


__all__ = [
    "CANON_ONTOLOGY_EVENT_FACT_MUTATION",
    "EventFactLifecycleWriter",
    "assert_canonical_event_metadata",
    "business_fact_from_event",
    "canonical_event_metadata",
]
