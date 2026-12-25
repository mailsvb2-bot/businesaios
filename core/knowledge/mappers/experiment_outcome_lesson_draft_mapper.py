from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..builders.lesson_builder import draft_from_observation
from ..enums import SourceKind
from ..types import LessonDraft


@dataclass(frozen=True)
class ExperimentOutcomeLessonDraftMapper:
    created_by: str = "knowledge-ingestion"

    def map(self, payload: Mapping[str, object]) -> LessonDraft:
        return draft_from_observation(
            payload, created_by=self.created_by, kind=SourceKind.EXPERIMENT, source_key="experiment_id",
            subject_key="primary_metric_key", title_prefix="Experiment", narrative_key="notes",
            default_narrative="experiment outcome recorded", tag_key="primary_metric_key", default_tag="metric",
            metadata_keys=("primary_metric_key", "rollout_decision"), ingestion="experiment outcome", evidence_key="variant_ids", outcome_key="result_ids",
        )
