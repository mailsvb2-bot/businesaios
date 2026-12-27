from __future__ import annotations

from typing import Any

from application.artifact.projector import ArtifactProjector
from application.document.facts import DOCUMENT_ARCHIVED, DOCUMENT_CREATED, DOCUMENT_REVISED
from application.document.projector import DocumentProjector
from application.ontology import EventFactLifecycleWriter, clamp_event_fact_time_ms
from contracts.artifact import ArtifactStatus
from contracts.document import Document, DocumentStatus
from reliability.idempotency_contract import IdempotencyStore

CANON_DOCUMENT_LIFECYCLE_OWNER = True


class DocumentRegistry:
    def __init__(self, *, event_store: Any, idempotency_store: IdempotencyStore) -> None:
        self._artifacts = ArtifactProjector(event_store)
        self._projector = DocumentProjector(event_store)
        self._writer = EventFactLifecycleWriter(event_store=event_store, idempotency_store=idempotency_store, registry_entity="document")

    _time = staticmethod(clamp_event_fact_time_ms)

    def _active_artifact(self, *, tenant_id: str, business_id: str, artifact_id: str) -> str:
        artifact = self._artifacts.get(
            tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id
        )
        if artifact.status is not ArtifactStatus.ACTIVE:
            raise ValueError("document requires active artifact")
        return artifact.artifact_id

    def create(
        self, *, tenant_id: str, business_id: str, document_id: str, artifact_id: str,
        idempotency_key: str, document_kind: str | None = None, title: str | None = None,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Document:
        bound_artifact = self._active_artifact(
            tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id
        )
        when = self._time(occurred_at_ms)
        candidate = Document(
            document_id=document_id,
            tenant_id=tenant_id,
            business_id=business_id,
            artifact_id=bound_artifact,
            document_kind=document_kind,
            title=title,
            created_at_ms=when,
            updated_at_ms=when,
        )
        payload = {
            "artifact_id": candidate.artifact_id,
            "document_kind": candidate.document_kind,
            "title": candidate.title,
        }
        read = lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, document_id=document_id)
        return self._writer.record_initial_entity(
            read=read, missing=LookupError, immutable_payload=lambda current: {key: getattr(current, key) for key in payload},
            mismatch="document already exists with different identity metadata", payload=payload, occurred_at_ms=when,
            missing_repair_error=ValueError("document already exists and create idempotency key does not match"),
            tenant_id=tenant_id, business_id=business_id, entity_id=document_id, operation="create",
            idempotency_key=idempotency_key, fact_type=DOCUMENT_CREATED, event_metadata=event_metadata,
        )

    def revise(
        self, *, tenant_id: str, business_id: str, document_id: str, artifact_id: str,
        idempotency_key: str, occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Document:
        current = self._projector.get(
            tenant_id=tenant_id, business_id=business_id, document_id=document_id
        )
        if current.status is DocumentStatus.ARCHIVED:
            raise ValueError("archived document cannot be revised")
        bound_artifact = self._active_artifact(
            tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id
        )
        payload = {"artifact_id": bound_artifact}
        return self._writer.transition_entity(
            current=current, read=lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, document_id=document_id),
            replay=current.artifact_id == bound_artifact,
            transition=lambda: (f"active:{current.revision}:{current.artifact_id}:{current.updated_at_ms}", max(current.updated_at_ms, self._time(occurred_at_ms))),
            missing_repair_error=ValueError("document already references artifact with another revision key"),
            tenant_id=tenant_id, business_id=business_id, entity_id=document_id, operation="revise",
            idempotency_key=idempotency_key, fact_type=DOCUMENT_REVISED, payload=payload, event_metadata=event_metadata,
        )

    def archive(
        self, *, tenant_id: str, business_id: str, document_id: str, idempotency_key: str,
        occurred_at_ms: int | None = None,
        event_metadata: dict[str, object] | None = None,
    ) -> Document:
        read = lambda: self._projector.get(tenant_id=tenant_id, business_id=business_id, document_id=document_id)
        current = read()
        return self._writer.transition_entity(
            current=current, read=read, replay=current.status is DocumentStatus.ARCHIVED,
            transition=lambda: (f"active:{current.revision}:{current.artifact_id}:{current.updated_at_ms}", max(current.updated_at_ms, self._time(occurred_at_ms))),
            missing_repair_error=ValueError("document already archived with another idempotency key"),
            tenant_id=tenant_id, business_id=business_id, entity_id=document_id, operation="archive",
            idempotency_key=idempotency_key, fact_type=DOCUMENT_ARCHIVED, payload={}, event_metadata=event_metadata,
        )

    def get(self, *, tenant_id: str, business_id: str, document_id: str) -> Document:
        return self._projector.get(
            tenant_id=tenant_id, business_id=business_id, document_id=document_id
        )

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Document, ...]:
        return self._projector.list_for_business(tenant_id=tenant_id, business_id=business_id)


__all__ = ["CANON_DOCUMENT_LIFECYCLE_OWNER", "DocumentRegistry"]
