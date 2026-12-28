"""Durable logical state revision is not bounded by the current wall clock."""
from __future__ import annotations

import os
import time
from contextlib import nullcontext
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from application.lead.facts import LEAD_FACT_TYPES
from application.lead.registry import LeadRegistry
from application.ontology import read_event_fact_rows
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend", ["memory", "sqlite", "postgres"])
def test_same_ms_monotonic_state_revision_is_durable_without_expanding_analytics(tmp_path, monkeypatch, backend):
    if backend == "postgres":
        dsn=os.getenv("BAI_TEST_STAGE39_POSTGRES_DSN")
        if not dsn: pytest.skip("isolated stage39 PostgreSQL DSN not supplied")
        parsed=urlparse(dsn)
        assert parsed.hostname=="127.0.0.1" and parsed.username=="bai_stage39" and parsed.path=="/bai_stage39_proof"
        factory=PostgresEventStore(dsn,enabled=True)
    elif backend=="sqlite":
        factory=SqliteEventStore(str(tmp_path/"state.sqlite"))
    else:
        factory=nullcontext(MemoryEventStore())
    scope=dict(tenant_id="state-parity-"+uuid4().hex,business_id="business")
    fixed=time.time_ns()//1_000_000
    monkeypatch.setattr(time,"time",lambda: fixed/1000)
    with factory as store:
        registry=LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        created=registry.create(**scope,lead_id="lead",idempotency_key="create",status="new",occurred_at_ms=fixed)
        updated=registry.update(**scope,lead_id="lead",idempotency_key="qualify",status="qualified",occurred_at_ms=fixed)
        assert updated.updated_at_ms==created.updated_at_ms+1==fixed+1
        assert registry.get(**scope,lead_id="lead")==updated
        assert registry.update(**scope,lead_id="lead",idempotency_key="qualify",status="qualified",occurred_at_ms=fixed)==updated
        rows=read_event_fact_rows(store,**scope,entity_id="lead",fact_types=LEAD_FACT_TYPES,include_recorded=True)
        assert [row["event_time_ms"] for row in rows]==[fixed,fixed+1]
        assert [row["observed_at_ms"] for row in rows]==[fixed,fixed+1]
        assert [row["recorded_at_ms"] for row in rows]==[fixed,fixed+1]
        assert len({row["fact_id"] for row in rows})==2
        # The existing analytics time window remains bounded: a logical future
        # mutation is visible to state readback, not retrospectively to history.
        bounded=list(store.iter_events(tenant_id=scope["tenant_id"],start_ms=0,end_ms=fixed,event_type=BUSINESS_FACT_EVENT_TYPE,after_append_seq=0))
        assert rows[-1]["fact_id"] not in {row["event_id"] for row in bounded}
        if backend=="sqlite":
            ordinary=list(store.iter_events(tenant_id=scope["tenant_id"],start_ms=0,event_type=BUSINESS_FACT_EVENT_TYPE))
            assert rows[-1]["fact_id"] not in {row["event_id"] for row in ordinary}
