from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..builders.lesson_builder import draft_from_observation
from ..enums import SourceKind
from ..types import LessonDraft


@dataclass(frozen=True)
class IncidentLessonDraftMapper:
    created_by: str = "knowledge-ingestion"

    def map(self, payload: Mapping[str, object]) -> LessonDraft:
        return draft_from_observation(
            payload, created_by=self.created_by, kind=SourceKind.INCIDENT, source_key="incident_id",
            subject_key="service", title_prefix="Incident", narrative_key="root_cause",
            default_narrative="incident recorded", tag_key="severity", default_tag="unknown",
            metadata_keys=("severity", "service"), ingestion="incident",
        )
