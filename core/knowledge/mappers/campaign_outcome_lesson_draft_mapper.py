from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ..builders.lesson_builder import draft_from_observation
from ..enums import SourceKind
from ..types import LessonDraft


@dataclass(frozen=True)
class CampaignOutcomeLessonDraftMapper:
    created_by: str = "knowledge-ingestion"

    def map(self, payload: Mapping[str, object]) -> LessonDraft:
        return draft_from_observation(
            payload, created_by=self.created_by, kind=SourceKind.CAMPAIGN, source_key="campaign_id",
            subject_key="channel", title_prefix="Campaign", narrative_key="insight",
            default_narrative="campaign outcome recorded", tag_key="channel", default_tag="unknown",
            metadata_keys=("channel", "objective"), ingestion="campaign outcome", evidence_key="creative_refs",
        )
