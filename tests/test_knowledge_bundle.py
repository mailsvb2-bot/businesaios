from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.knowledge.enums import SourceKind
from core.knowledge.types import LessonDraft, MemoryRetrieval, TagSet
from runtime.boot.knowledge_boot import build_knowledge_services
from runtime.platform.event_store.memory_event_store import MemoryEventStore


def test_knowledge_bundle_records_and_retrieves() -> None:
    bundle = build_knowledge_services(event_store=MemoryEventStore(), tenant_id="tenant-a")
    lesson = bundle.command_service.record_lesson(
        LessonDraft(
            subject="pricing",
            title="Keep moderate discounting",
            narrative="Moderate discounting preserved margin.",
            source_kind=SourceKind.EXPERIMENT,
            source_ref="exp-7",
            tags=TagSet.from_iterable(["pricing", "discount"]),
            observed_at=datetime.now(tz=UTC) - timedelta(days=2),
            created_by="tester",
            evidence_refs=("e1",),
        )
    )
    summary = bundle.query_service.retrieve_memory(
        MemoryRetrieval(
            target_subject="pricing",
            task="discount policy",
            tags=TagSet.from_iterable(["pricing"]),
            now=datetime.now(tz=UTC),
            strict_mode=True,
        )
    )
    assert lesson.lesson_id
    assert summary.entries

def test_observation_mappers_preserve_source_and_retrieve_recorded_evidence() -> None:
    from core.knowledge.mappers.campaign_outcome_lesson_draft_mapper import CampaignOutcomeLessonDraftMapper
    from core.knowledge.mappers.experiment_outcome_lesson_draft_mapper import ExperimentOutcomeLessonDraftMapper
    from core.knowledge.mappers.incident_lesson_draft_mapper import IncidentLessonDraftMapper
    from core.knowledge.mappers.lesson_draft_ingestion import LessonDraftIngestionAdapter

    adapter = LessonDraftIngestionAdapter(ExperimentOutcomeLessonDraftMapper(), IncidentLessonDraftMapper(), CampaignOutcomeLessonDraftMapper())
    now = datetime.now(tz=UTC) - timedelta(days=1)
    common = {'subject': 'growth', 'observed_at': now}
    drafts = (
        adapter.from_incident({**common, 'incident_id': 'incident', 'summary': 'safe recovery', 'evidence_refs': ['i'], 'outcome_refs': ['r']}),
        adapter.from_campaign_outcome({**common, 'campaign_id': 'campaign', 'insight': 'campaign data', 'creative_refs': ['c'], 'outcome_refs': ['r']}),
        adapter.from_experiment_outcome({**common, 'experiment_id': 'experiment', 'notes': 'experiment data', 'variant_ids': ['e'], 'result_ids': ['r']}),
    )
    bundle = build_knowledge_services(event_store=MemoryEventStore(), tenant_id='tenant-a')
    for draft, kind, evidence in zip(drafts, (SourceKind.INCIDENT, SourceKind.CAMPAIGN, SourceKind.EXPERIMENT), ('i', 'c', 'e'), strict=True):
        assert draft.source_kind == kind and draft.evidence_refs == (evidence,) and draft.outcome_refs == ('r',)
        stored = bundle.command_service.record_lesson(draft)
        assert stored.source_ref == draft.source_ref and stored.evidence_refs == (evidence,)
