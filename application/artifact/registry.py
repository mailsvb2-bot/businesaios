from __future__ import annotations

from typing import Any

from application.artifact.projector import ARTIFACT_ARCHIVED, ARTIFACT_CREATED, ArtifactProjector
from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms
from contracts.artifact import Artifact, ArtifactStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_ARTIFACT_LIFECYCLE_OWNER = True


class ArtifactRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._projector = ArtifactProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="artifact")

    _time = staticmethod(clamp_event_fact_time_ms)

    def create(
        self, *, tenant_id: str, business_id: str, artifact_id: str, idempotency_key: str,
        artifact_kind: str | None = None, storage_ref: str | None = None,
        content_sha256: str | None = None, media_type: str | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Artifact:
        when = self._time(occurred_at_ms)
        candidate = Artifact(
            artifact_id=artifact_id,
            tenant_id=tenant_id,
            business_id=business_id,
            artifact_kind=artifact_kind,
            storage_ref=storage_ref,
            content_sha256=content_sha256,
            media_type=media_type,
            created_at_ms=when,
            updated_at_ms=when,
        )
        payload = {
            "artifact_kind": candidate.artifact_kind,
            "storage_ref": candidate.storage_ref,
            "content_sha256": candidate.content_sha256,
            "media_type": candidate.media_type,
        }
        read = lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id)
        return self._writer.record_initial_entity(
            read=read, missing=LookupError, immutable_payload=lambda current: {key: getattr(current, key) for key in payload},
            mismatch="artifact already exists with different immutable metadata", payload=payload, occurred_at_ms=when,
            missing_repair_error=ValueError("artifact already exists and create idempotency key does not match"),
            tenant_id=tenant_id, business_id=business_id, entity_id=artifact_id, operation="create",
            idempotency_key=idempotency_key, fact_type=ARTIFACT_CREATED, event_metadata=event_metadata,
        )

    def archive(
        self, *, tenant_id: str, business_id: str, artifact_id: str, idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Artifact:
        read = lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id)
        current = read()
        return self._writer.transition_entity(
            current=current, read=read, replay=current.status is ArtifactStatus.ARCHIVED,
            transition=lambda: (f"{current.status.value}:{current.updated_at_ms}", max(current.updated_at_ms, self._time(occurred_at_ms))),
            missing_repair_error=ValueError("artifact already archived with another idempotency key"),
            tenant_id=tenant_id, business_id=business_id, entity_id=artifact_id, operation="archive",
            idempotency_key=idempotency_key, fact_type=ARTIFACT_ARCHIVED, payload={}, event_metadata=event_metadata,
        )

    def get(self, *, tenant_id: str, business_id: str, artifact_id: str) -> Artifact:
        return self._projector.get(
            tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id
        )

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Artifact, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


__all__ = ["ArtifactRegistry", "CANON_ARTIFACT_LIFECYCLE_OWNER"]
