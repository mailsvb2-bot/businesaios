"""One authoritative schedule across independent writers, tied wall clocks and replay."""
from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest

from application.business_flows import event_owner_flow as eo
from application.business_flows import public_events as pe
from application.business_flows.projection import flow_payloads
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_same_timestamp_concurrent_schedule_writes_use_append_order(tmp_path, backend):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    tenant = "event-schedule-" + uuid4().hex
    business = "school"
    now = datetime.now(UTC)
    created = eo.create_and_publish(title="Вебинар", starts_at=now+timedelta(days=20),
        timezone_name="Europe/Moscow", now=now, connections=[], notify=False, business_id=business)
    eid = created[0]["event_id"]
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(str(tmp_path / "events.db")))

    def history(store):
        return flow_payloads(store, tenant_id=tenant, event_type="event_series@v1")

    def append(store, fact, event_id, when, owner_business=business):
        store.append_event(dict(tenant_id=tenant, event_type="event_series@v1", source="test", user_id="owner",
            decision_id=event_id, correlation_id=event_id, payload={**fact, "business_id": owner_business},
            timestamp_ms=when, event_id=event_id))

    with factory() as store:
        for i, fact in enumerate(created):
            append(store, fact, f"{tenant}-create-{i}", i+1)
        initial = pe.replay(history(store)).events[eid]
    barrier, first_committed = Barrier(2), Event()

    def writer(first):
        with factory() as store:
            facts = history(store)
            ev = pe.replay(facts).events[eid]
            assert ev.schedule_revision == initial.schedule_revision
            start = now + timedelta(days=22 if first else 23)
            local = start.astimezone(eo.ZoneInfo(ev.timezone)).strftime("%Y-%m-%d %H:%M")
            _, change = eo.schedule_editor(facts, ev, "pub_session_set",
                f"{ev.schedule_revision} | 1 | {local} | 75 | https://example.org/{'first' if first else 'second'}", now=now)
            barrier.wait(timeout=10)
            if not first:
                assert first_committed.wait(timeout=10)
            # Later insertion deliberately has lexically smaller ID; timestamp order
            # would retroactively replace the already confirmed winner on PostgreSQL.
            event_id = f"{tenant}-{'zzz' if first else 'aaa'}"
            append(store, change, event_id, 100000)
            current = pe.replay(history(store)).events[eid]
            if first:
                first_committed.set()
                assert current.join_url.endswith("/first")
            else:
                if backend == "sqlite":
                    with pytest.raises(sqlite3.IntegrityError):
                        append(store, change, event_id, 100000)
                else:
                    append(store, change, event_id, 100000)  # idempotent retry of same durable event
            return current.join_url

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(writer, True), pool.submit(writer, False)
        assert a.result(timeout=30) == b.result(timeout=30) == "https://example.org/first"
    with factory() as store:
        board = pe.replay(history(store))
        current = board.events[eid]
        assert current.schedule_revision == initial.schedule_revision+1
        assert eo.sessions_of(history(store), eid)[0]["join_url"] == "https://example.org/first"
        _, forged = eo.schedule_editor(history(store), current, "pub_session_set",
            f"{current.schedule_revision} | 1 | 2099-12-01 09:00 | 75 | https://example.org/foreign", now=now)
        append(store, forged, f"{tenant}-cross-business", 100001, "other")
        assert pe.replay(history(store)).events[eid] == current
        assert len([p for p in history(store) if p.get("step") == "pub_event_sessions"]) == 3
