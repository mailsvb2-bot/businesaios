from __future__ import annotations

from dataclasses import replace
from typing import Any

from contracts.artifact import Artifact, ArtifactNotFound, ArtifactStatus
from application.ontology import read_event_fact_rows

ARTIFACT_CREATED = "artifact.created"
ARTIFACT_ARCHIVED = "artifact.archived"
ARTIFACT_FACT_TYPES = frozenset({ARTIFACT_CREATED, ARTIFACT_ARCHIVED})

CANON_ARTIFACT_PROJECTOR = True


class ArtifactHistoryInvariantViolation(RuntimeError):
    pass


class ArtifactProjector:
    def __init__(self, event_store: Any) -> None:
        self._events = event_store

    def _facts(
        self, *, tenant_id: str, business_id: str, artifact_id: str | None = None
    ) -> list[dict[str, object]]:
        return read_event_fact_rows(self._events, tenant_id=tenant_id, business_id=business_id,
            fact_types=ARTIFACT_FACT_TYPES, entity_id=artifact_id,
        )

    def get(self, *, tenant_id: str, business_id: str, artifact_id: str) -> Artifact:
        facts = self._facts(tenant_id=tenant_id, business_id=business_id, artifact_id=artifact_id)
        created_rows = [row for row in facts if row["fact_type"] == ARTIFACT_CREATED]
        if not created_rows:
            raise ArtifactNotFound(f"artifact not found: {artifact_id}")
        if len(created_rows) != 1:
            raise ArtifactHistoryInvariantViolation("artifact history contains multiple create facts")
        created = created_rows[0]
        payload = dict(created["payload"])
        artifact = Artifact(
            artifact_id=str(artifact_id),
            tenant_id=str(tenant_id),
            business_id=str(business_id),
            artifact_kind=payload.get("artifact_kind"),
            storage_ref=payload.get("storage_ref"),
            content_sha256=payload.get("content_sha256"),
            media_type=payload.get("media_type"),
            created_at_ms=int(created["event_time_ms"]),
            updated_at_ms=int(created["event_time_ms"]),
        )
        for row in facts:
            if row is created:
                continue
            if artifact.status is ArtifactStatus.ARCHIVED:
                raise ArtifactHistoryInvariantViolation("artifact history continues after archive")
            if row["fact_type"] == ARTIFACT_CREATED:
                raise ArtifactHistoryInvariantViolation("artifact history contains multiple create facts")
            if row["fact_type"] == ARTIFACT_ARCHIVED:
                when = int(row["event_time_ms"])
                if when < artifact.created_at_ms:
                    raise ArtifactHistoryInvariantViolation("artifact archive predates creation")
                artifact = replace(
                    artifact,
                    status=ArtifactStatus.ARCHIVED,
                    updated_at_ms=max(artifact.updated_at_ms, when),
                    archived_at_ms=when,
                )
        return artifact

    def list_for_business(self, *, tenant_id: str, business_id: str) -> tuple[Artifact, ...]:
        ids = sorted({str(row["entity_id"]) for row in self._facts(tenant_id=tenant_id, business_id=business_id)})
        return tuple(
            self.get(tenant_id=tenant_id, business_id=business_id, artifact_id=value)
            for value in ids
        )


__all__ = ["ArtifactHistoryInvariantViolation", "ArtifactProjector", "CANON_ARTIFACT_PROJECTOR"]
