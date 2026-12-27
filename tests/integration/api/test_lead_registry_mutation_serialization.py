"""Real independent process LeadRegistry mutations serialize current revision/readback."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from application.lead.projector import LeadProjector
from application.lead.registry import LeadRegistry
from contracts.lead import LeadLifecycleStatus
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

_WORKER = """
import json, os, time
from pathlib import Path
from application.lead.registry import LeadRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
store = PostgresEventStore(os.environ['TEST_LEAD_DSN'], enabled=True) if os.environ['TEST_LEAD_BACKEND'] == 'postgres' else SqliteEventStore(os.environ['TEST_LEAD_PATH'])
scope = json.loads(os.environ['TEST_LEAD_SCOPE'])
arguments = json.loads(os.environ['TEST_LEAD_ARGUMENTS'])
ready = Path(os.environ['TEST_LEAD_READY'])
entered = Path(os.environ['TEST_LEAD_ENTERED'])
release = Path(os.environ['TEST_LEAD_RELEASE'])
with store:
    registry = LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
    if os.environ['TEST_LEAD_HOLD'] == '1':
        persist = registry._persist
        def held(*a, **kw):
            entered.touch()
            deadline = time.monotonic() + 40
            while not release.exists() and time.monotonic() < deadline:
                time.sleep(.025)
            assert release.exists(), 'parent did not release first process'
            return persist(*a,**kw)
        registry._persist = held
    ready.touch()
    try:
        lead = getattr(registry,os.environ['TEST_LEAD_OP'])(**scope,**arguments)
        result = {'accepted':True,'revision':lead.updated_at_ms}
    except (ValueError,RuntimeError,LookupError) as exc:
        result = {'accepted':False,'reason':str(exc)}
    print(json.dumps(result),flush=True)
"""


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("first_op", ["create", "record_work", "update", "archive"])
def test_distinct_registry_processes_cannot_use_same_stale_lead_revision(tmp_path, backend, first_op):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    db_path = str(tmp_path / "serialized-leads.sqlite")
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(db_path))
    scope = {"tenant_id": "lead-race-" + uuid4().hex, "business_id": "b", "lead_id": "target"}
    other = {**scope, "lead_id": "independent"}
    with factory() as store:
        reg = LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        reg.create(**other,idempotency_key="other",status="new",occurred_at_ms=1000)
        if first_op != "create":
            lead = reg.create(**scope,idempotency_key="seed",status="qualified",occurred_at_ms=1000)
            revision = lead.updated_at_ms
    if first_op == "create":
        first_args = {"source":"site","status":"new","idempotency_key":"first","occurred_at_ms":1000}
        second_args = {"source":"other-source","status":"new","idempotency_key":"second","occurred_at_ms":1000}
        second_op = "create"
    else:
        first_args = {"idempotency_key":"first","occurred_at_ms":revision}
        if first_op == "record_work":
            first_args.update(actor_id="owner-a",expected_updated_at_ms=revision,next_contact_at_ms=2000,next_contact_action="prepare_offer")
        elif first_op == "update":
            first_args.update(status="do_not_contact")
        second_args = {"idempotency_key":"second","actor_id":"owner-b","expected_updated_at_ms":revision,
            "next_contact_at_ms":3000,"next_contact_action":"manual_contact"}
        second_op = "record_work"
    env = {**os.environ,"PYTHONPATH":str(Path(__file__).resolve().parents[3]),"PYTHONNOUSERSITE":"1",
        "TEST_LEAD_BACKEND":backend,"TEST_LEAD_DSN":dsn or "","TEST_LEAD_PATH":db_path,
        "TEST_LEAD_SCOPE":json.dumps(scope),"TEST_LEAD_ENTERED":str(tmp_path/"entered"),
        "TEST_LEAD_RELEASE":str(tmp_path/"release")}
    processes = []
    def launch(which,op,arguments,hold):
        ready = tmp_path / (which+"-ready")
        process = subprocess.Popen([sys.executable,"-c",_WORKER],text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            env={**env,"TEST_LEAD_OP":op,"TEST_LEAD_ARGUMENTS":json.dumps(arguments),"TEST_LEAD_HOLD":str(int(hold)),
                 "TEST_LEAD_READY":str(ready)})
        processes.append(process)
        return process,ready
    def wait_ready(process,marker):
        deadline = time.monotonic()+30
        while not marker.exists() and process.poll() is None and time.monotonic()<deadline:
            time.sleep(.025)
        if process.poll() is not None:
            out, errors = process.communicate()
            pytest.fail(out+errors)
        assert marker.exists()
    def result(process):
        out, errors = process.communicate(timeout=20)
        assert process.returncode == 0, out+errors
        return json.loads(out.strip().splitlines()[-1])
    try:
        a, marker_a = launch("a",first_op,first_args,True)
        wait_ready(a,marker_a)
        wait_ready(a,tmp_path/"entered")
        b, marker_b = launch("b",second_op,second_args,False)
        wait_ready(b,marker_b)
        # Separate registry/connection/key must wait before reading the stale lead.
        time.sleep(.3)
        assert b.poll() is None, "second writer ran before first lead committed"
        # Another lead can progress independently, proving lock scope is not whole-tenant/whole-DB.
        with factory() as store:
            reg = LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
            assert reg.update(**other,idempotency_key="other-update",status="qualified").status=="qualified"
        (tmp_path/"release").touch()
        first, second = result(a),result(b)
        assert first["accepted"] and not second["accepted"],(first,second)
        assert second["reason"] in {"lead_stage_stale","archived lead cannot be updated",
            "lead already exists with different identity metadata","lead_next_contact_closed"}
    finally:
        (tmp_path/"release").touch()
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
    with factory() as reopened:
        current = LeadProjector(reopened).get(**scope)
        rows = LeadProjector(reopened)._facts(**scope)
        assert len(rows)==(1 if first_op=="create" else 2)
        assert current.updated_at_ms==first["revision"]
        if first_op=="record_work":
            assert current.next_contact_at_ms==2000 and current.next_contact_action=="prepare_offer"
        elif first_op=="archive":
            assert current.lifecycle_status is LeadLifecycleStatus.ARCHIVED and current.next_contact_at_ms is None
        elif first_op=="update":
            assert current.status=="do_not_contact" and current.next_contact_at_ms is None
        else:
            assert current.source=="site"


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_mature_advisory_cohort_exclusive_lock_fences_new_canonical_facts(tmp_path, backend):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from application.lead.registry import commercial_cohort_serialization

    dsn=os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend=="postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory=(lambda:PostgresEventStore(dsn,enabled=True)) if backend=="postgres" else (lambda:SqliteEventStore(str(tmp_path/"cohort.sqlite")))
    scope={"tenant_id":"cohort-"+uuid4().hex,"business_id":"business"}
    entered,finished=Event(),Event()
    def create():
        with factory() as store:
            entered.set()
            reg=LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
            value=reg.create(**scope,lead_id="lead",idempotency_key="lead",status="new")
            finished.set()
            return value
    with ThreadPoolExecutor(max_workers=1) as pool, factory() as store:
        with commercial_cohort_serialization(store,**scope,shared=False):
            future=pool.submit(create)
            assert entered.wait(5)
            assert not finished.wait(.3)
            assert LeadProjector(store).commercial_history(**scope)==()
            other=LeadRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
            # Unrelated business is not held by advisory lock.
            assert other.create(tenant_id=scope["tenant_id"],business_id="foreign",lead_id="other",idempotency_key="other",status="new").lead_id=="other"
        assert future.result(timeout=15).lead_id=="lead"
        assert len(LeadProjector(store).commercial_history(**scope))==1
