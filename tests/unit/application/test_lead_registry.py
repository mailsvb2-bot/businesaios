from __future__ import annotations

from threading import RLock

import pytest

from application.lead import LeadHistoryInvariantViolation, LeadProjector, LeadRegistry
from contracts.event_store import BusinessFactV1, canonical_business_event_contract
from contracts.lead import LeadLifecycleStatus, LeadNotFound
from reliability.idempotency_store import InMemoryIdempotencyStore


class MemoryEventStore:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self._lock = RLock()

    def serialized_effect(self, resource, *, shared=False):
        return self._lock

    def append_event(self, event: dict) -> None:
        self.events.append(dict(event))

    def iter_events(self, *, tenant_id: str, start_ms: int, end_ms=None, user_id=None, event_type=None, after_append_seq=None):
        assert after_append_seq in (None, 0)  # test store enumerates append order
        for event in self.events:
            if str(event.get("tenant_id") or "") != str(tenant_id):
                continue
            if int(event.get("timestamp_ms") or 0) < int(start_ms):
                continue
            if end_ms is not None and int(event.get("timestamp_ms") or 0) > int(end_ms):
                continue
            if event_type is not None and str(event.get("event_type") or "") != str(event_type):
                continue
            yield dict(event)


def _registry() -> tuple[LeadRegistry, MemoryEventStore]:
    events = MemoryEventStore()
    return LeadRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore()), events


def test_lead_lifecycle_is_pii_minimal_scoped_and_idempotent() -> None:
    registry, events = _registry()
    created = registry.create(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="create-1", source="website", occurred_at_ms=100,
    )
    assert created.source == "website"
    assert created.status is None
    assert created.lifecycle_status is LeadLifecycleStatus.ACTIVE
    assert len(events.events) == 1
    replay = registry.create(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="create-1", source="website", occurred_at_ms=999,
    )
    assert replay == created
    assert len(events.events) == 1

    updated = registry.update(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="qualify-1", status="qualified", occurred_at_ms=200,
    )
    assert updated.source == "website"
    assert updated.status == "qualified"
    assert len(events.events) == 2

    archived = registry.archive(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="archive-1", occurred_at_ms=300,
    )
    assert archived.lifecycle_status is LeadLifecycleStatus.ARCHIVED
    assert archived.archived_at_ms == 300
    assert len(events.events) == 3


def test_lead_lifecycle_propagates_canonical_event_metadata_and_replay_fails_closed() -> None:
    registry, events = _registry()
    create_metadata = { "actor_id": "owner-1", "decision_id": "decision-create", "correlation_id": "lead-flow-1", "evidence_ids": ("evidence-create",), }
    created = registry.create( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="create-meta", source="website", occurred_at_ms=100, event_metadata=create_metadata, )
    replay = registry.create( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="create-meta", source="website", occurred_at_ms=999, event_metadata=create_metadata, )
    assert replay == created
    assert len(events.events) == 1
    created_event = events.events[0]
    assert created_event["decision_id"] == "decision-create"
    assert canonical_business_event_contract(created_event)["actor_id"] == "owner-1"
    assert canonical_business_event_contract(created_event)["evidence_ids"] == ("evidence-create",)
    with pytest.raises(ValueError, match="event metadata"):
        registry.create( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="create-meta", source="website", occurred_at_ms=100, event_metadata={**create_metadata, "actor_id": "owner-2"}, )
    update_metadata = { "actor_id": "owner-1", "decision_id": "decision-update", "correlation_id": "lead-flow-1", }
    updated = registry.update( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="update-meta", status="qualified", occurred_at_ms=200, event_metadata=update_metadata, )
    replayed_update = registry.update( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="update-meta", status="qualified", occurred_at_ms=999, event_metadata=update_metadata, )
    assert replayed_update == updated
    assert len(events.events) == 2
    with pytest.raises(ValueError, match="event metadata"):
        registry.update( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="update-meta", status="qualified", occurred_at_ms=200, event_metadata={**update_metadata, "actor_id": "owner-2"}, )
    archive_metadata = {"actor_id": "owner-1", "decision_id": "decision-archive"}
    archived = registry.archive( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="archive-meta", occurred_at_ms=300, event_metadata=archive_metadata, )
    replayed_archive = registry.archive( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="archive-meta", occurred_at_ms=999, event_metadata=archive_metadata, )
    assert replayed_archive == archived
    assert len(events.events) == 3
    with pytest.raises(ValueError, match="event metadata"):
        registry.archive( tenant_id="tenant-1", business_id="business-1", lead_id="lead-1", idempotency_key="archive-meta", occurred_at_ms=300, event_metadata={**archive_metadata, "actor_id": "owner-2"}, )


def test_lead_source_cannot_be_rewritten_and_archived_lead_cannot_update() -> None:
    registry, _ = _registry()
    registry.create(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="create", source="website", occurred_at_ms=100,
    )
    with pytest.raises(ValueError, match="source cannot be rewritten"):
        registry.update(
            tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
            idempotency_key="rewrite", source="cold_call", occurred_at_ms=200,
        )
    registry.archive(
        tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
        idempotency_key="archive", occurred_at_ms=300,
    )
    with pytest.raises(ValueError, match="archived lead"):
        registry.update(
            tenant_id="tenant-1", business_id="business-1", lead_id="lead-1",
            idempotency_key="after-archive", status="won", occurred_at_ms=400,
        )


def test_lead_projection_is_tenant_and_business_scoped() -> None:
    events = MemoryEventStore()
    claims = InMemoryIdempotencyStore()
    registry = LeadRegistry(event_store=events, idempotency_store=claims)
    registry.create(
        tenant_id="tenant-1", business_id="business-1", lead_id="shared",
        idempotency_key="one", source="site-a", occurred_at_ms=100,
    )
    registry.create(
        tenant_id="tenant-2", business_id="business-2", lead_id="shared",
        idempotency_key="two", source="site-b", occurred_at_ms=100,
    )
    projector = LeadProjector(events)
    assert projector.get(tenant_id="tenant-1", business_id="business-1", lead_id="shared").source == "site-a"
    assert projector.get(tenant_id="tenant-2", business_id="business-2", lead_id="shared").source == "site-b"
    with pytest.raises(LeadNotFound):
        projector.get(tenant_id="tenant-1", business_id="business-2", lead_id="shared")


def test_lead_projector_fails_closed_on_corrupted_history() -> None:
    events = MemoryEventStore()
    events.append_event(BusinessFactV1(
        fact_id="lead-corrupt-update", tenant_id="tenant-1", business_id="business-1",
        fact_type="lead.updated", entity_id="lead-1", event_time_ms=100, observed_at_ms=100,
        source="lead_registry", payload={"source": "website", "status": "qualified"},
    ).as_event())
    events.append_event(BusinessFactV1(
        fact_id="lead-corrupt-create", tenant_id="tenant-1", business_id="business-1",
        fact_type="lead.created", entity_id="lead-1", event_time_ms=200, observed_at_ms=200,
        source="lead_registry", payload={"source": "website", "status": None},
    ).as_event())
    with pytest.raises(LeadHistoryInvariantViolation, match="begin with exactly one create"):
        LeadProjector(events).get(tenant_id="tenant-1", business_id="business-1", lead_id="lead-1")


def test_lead_projection_survives_sqlite_event_store_restart(tmp_path) -> None:
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    path = tmp_path / "lead-events.sqlite3"
    with SqliteEventStore(str(path)) as events:
        registry = LeadRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
        registry.create(
            tenant_id="tenant-real", business_id="business-real", lead_id="lead-real",
            idempotency_key="create-real", source="referral", status="new", occurred_at_ms=123,
            customer_id="canonical-customer", conversation_id="canonical-conversation", channel="telegram",
            origin_message_id="message:" + "a" * 32,
        )
        registry.update(
            tenant_id="tenant-real", business_id="business-real", lead_id="lead-real",
            idempotency_key="status-real", status="qualified", occurred_at_ms=234,
        )
    with SqliteEventStore(str(path)) as events:
        restored = LeadProjector(events).get(
            tenant_id="tenant-real", business_id="business-real", lead_id="lead-real"
        )
    assert restored.source == "referral"
    assert restored.status == "qualified"
    assert restored.origin_message_id == "message:" + "a" * 32
    assert restored.created_at_ms == 123
    assert restored.updated_at_ms == 234


def test_lead_origin_cannot_be_a_raw_provider_contact_or_rewritten():
    registry, events = _registry()
    scope = dict(tenant_id="t", business_id="b", lead_id="lead", customer_id="c", conversation_id="conv", channel="telegram")
    with pytest.raises(ValueError, match="canonical commercial message"):
        registry.create(**scope, idempotency_key="raw", origin_message_id="external-personal-contact")
    original = "message:"+"a"*32
    registry.create(**scope, idempotency_key="valid", origin_message_id=original)
    with pytest.raises(ValueError, match="different identity"):
        registry.create(**scope, idempotency_key="rewrite", origin_message_id="message:"+"b"*32)
    assert len(events.events) == 1


def test_loss_history_uses_exact_last_transition_and_never_guesses_stage():
    registry, events = _registry()
    scope = {"tenant_id":"tenant-1","business_id":"business-1"}
    registry.create(**scope,lead_id="one",idempotency_key="create",status="qualified",occurred_at_ms=100)
    registry.record_work(**scope,lead_id="one",actor_id="owner",idempotency_key="lost",status="lost",occurred_at_ms=200)
    [(lead, loss)] = registry.list_with_loss_stage(**scope)
    assert lead.status=="lost" and loss[:4]==("qualified",events.events[0]["event_id"],events.events[1]["event_id"],200)
    registry.record_work(**scope,lead_id="one",actor_id="owner",idempotency_key="note",status="lost",note="not a causal diagnosis",occurred_at_ms=300)
    assert registry.list_with_loss_stage(**scope)[0][1]==loss
    registry.record_work(**scope,lead_id="one",actor_id="owner",idempotency_key="reopen",status="new",occurred_at_ms=400)
    assert registry.list_with_loss_stage(**scope)[0][1] is None
    registry.record_work(**scope,lead_id="one",actor_id="owner",idempotency_key="late-loss",status="lost",occurred_at_ms=150)
    assert registry.list_with_loss_stage(**scope)[0][1][:4]==("new",events.events[3]["event_id"],events.events[4]["event_id"],401)
    registry.create(**scope,lead_id="two",idempotency_key="create-other",status="lost",occurred_at_ms=100)
    assert registry.list_with_loss_stage(**scope)[1][1][:2]==("unknown",None)
    assert registry.list_with_loss_stage(tenant_id="tenant-1",business_id="other")==()
    assert registry.list_for_business(**scope)==tuple(x[0] for x in registry.list_with_loss_stage(**scope))


def test_commercial_history_never_uses_backdated_qualification_before_recorded_time():
    registry, events = _registry()
    scope = {"tenant_id":"tenant","business_id":"business","lead_id":"lead"}
    registry.create(**scope,idempotency_key="create",status="new",occurred_at_ms=100)
    registry.record_work(**scope,actor_id="owner",idempotency_key="q",status="qualified",occurred_at_ms=200,
        event_metadata={"recorded_at_ms":500})
    registry.record_work(**scope,actor_id="owner",idempotency_key="note",status="qualified",note="not another transition",occurred_at_ms=600)
    lead, loss, (birth, qualified) = registry.commercial_history(tenant_id="tenant",business_id="business")[0]
    assert lead.status=="qualified" and loss is None
    assert birth==(events.events[0]["event_id"],100) and qualified==((events.events[1]["event_id"],500),)
    registry.record_work(**scope,actor_id="owner",idempotency_key="reopen",status="contacted",occurred_at_ms=700)
    registry.record_work(**scope,actor_id="owner",idempotency_key="bad-time",status="qualified",occurred_at_ms=800,
        event_metadata={"recorded_at_ms":750})
    assert registry.commercial_history(tenant_id="tenant",business_id="business")[0][2][1]==qualified
    assert registry.list_with_loss_stage(tenant_id="tenant",business_id="business")[0][1] is None


def test_explicit_creation_receipts_do_not_modify_legacy_mature_tuple():
    registry, events = _registry()
    scope={"tenant_id":"tenant","business_id":"business"}
    registry.create(**scope,lead_id="one",idempotency_key="create",status="new",occurred_at_ms=100)
    history=registry.commercial_history(**scope)
    assert registry.commercial_history(**scope,include_known_creation=True)==(history,{events.events[0]["event_id"]})
    del events.events[0]["payload"]["observed_at_ms"]
    assert registry.commercial_history(**scope)==history
    assert registry.commercial_history(**scope,include_known_creation=True)==(history,set())


def test_lead_next_command_uses_canonical_timezone_request_fence():
    import json
    from datetime import UTC, datetime

    from application.lead.registry import parse_lead_work
    from contracts.action_budget import owner_request_timezone_matches

    payload = {"lead_id": "lead", "local_start": "2030-01-20T10:00"}
    for requested in ({}, {"timezone": None}, {"timezone": "Europe/Moscow"}):
        data = {**payload, **requested}
        assert not owner_request_timezone_matches(data, "Europe/Berlin")
        with pytest.raises(ValueError, match="lead_next_timezone_changed"):
            parse_lead_work("crm_next", json.dumps(data), actor="owner", members=set(), tz="Europe/Berlin")
    data = {**payload, "timezone": "Europe/Berlin"}
    assert owner_request_timezone_matches(data, "Europe/Berlin")
    assert not owner_request_timezone_matches(data, None)
    with pytest.raises(ValueError, match="lead_next_timezone_changed"):
        parse_lead_work("crm_next", json.dumps(data), actor="owner", members=set())
    lead, change = parse_lead_work("crm_next", json.dumps(data), actor="owner", members=set(), tz="Europe/Berlin")
    assert lead == "lead" and change["next_contact_at_ms"] == int(datetime(2030, 1, 20, 9, tzinfo=UTC).timestamp() * 1000)
