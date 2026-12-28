"""Independent durable stores serialize consent writes and synthetic provider dispatch."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.business_flows import sales
from application.business_flows import sales_ai as sa
from application.decisioning.authenticated_command import durable_experiment_owner
from application.organization.registry import OrganizationRegistry
from core.events.log import EventLog
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime._internal.effects_domains.admin_state_support import perform_admin_toggle
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_sales_pipeline
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("revocation", ["owner_off", "lead_optout", "owner_role"])
def test_owner_consent_revocation_serializes_against_real_executor_egress(tmp_path, monkeypatch, backend, revocation):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(str(tmp_path / "events.sqlite")))
    monkeypatch.setenv("MARKETING_LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    tenant, business, actor = "consent-lock-"+uuid4().hex, "business-a", "owner"
    entered, release, off_started, off_done = Event(), Event(), Event(), Event()
    calls = []
    def run(store, handler, op, arg, provider=None):
        def track(**kw):
            store.append_event({"tenant_id":tenant, **kw})
            return {"ok":True}
        def send(**kw):
            if kw.get("track_event_type"):
                track(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=kw["user_id"])
            return {"ok":True,"router_evidence":{"source":"telegram","message_id":1}}
        effects = SimpleNamespace(track_event=track,send_message=send,marketing_llm_complete=provider)
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex,correlation_id=uuid4().hex))
        return handler({"tenant_id":tenant,"business_id":business,"user_id":actor,"op":op,"arg":arg},effects,env,event_store=store)
    def provider(**kw):
        calls.append(kw["expected_target"])
        entered.set()
        assert release.wait(10)
        return {"ok":True,"text":json.dumps({"intent":"booking","reply":"Synthetic draft","need_is_specific":True,
            "purchase_intent_explicit":True,"purchase_readiness":.9,"confidence":.95,"explicit_human_request":False,
            "sensitive_context":False,"negative_sentiment":False})}
    with factory() as store:
        OrganizationRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id=tenant,business_id=business,organization_id=business,name="Test",idempotency_key="org")
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"root",
                            "payload":{"target_user_id":actor,"role":"owner","business_id":business,"enabled":True}})
        assert run(store,handle_business_admin,"setting","sales_ai = on")["ok"]
        assert run(store,handle_sales_pipeline,"add","Synthetic | site")["ok"]
        facts, consent = sa.read_snapshot(store,tenant,business)
        lead, = sales.replay(facts).leads.values()
        assert sa.capture_context(consent,business,"gigachat")
    def draft():
        with factory() as store:
            return run(store,handle_sales_pipeline,"ai",lead.lead_id+" | Synthetic inquiry",provider)
    def revoke():
        with factory() as store:
            off_started.set()
            if revocation == "owner_role":
                result = perform_admin_toggle(SimpleNamespace(event_store=store), decision_id=uuid4().hex,correlation_id=uuid4().hex,
                    tenant_id=tenant,admin_id="fixture-root",target_user_id=actor,field_name="role",field_value="owner",enabled=False,
                    notify_text=None,notify_reply_markup=None,callback_query_id=None,channel="web",channel_policy=None,
                    event_log=EventLog(store,tenant=tenant),scope_business_id=business)
            else:
                result = (run(store,handle_business_admin,"setting","sales_ai = off") if revocation == "owner_off" else
                          run(store,handle_sales_pipeline,"optout",lead.lead_id+" | подтвердить"))
            off_done.set()
            return result
    def unrelated():
        other_tenant = tenant+"-other" if revocation == "owner_role" else tenant
        with factory() as store, sa.consent_serialization(store,other_tenant,"business-b"), sa.authorization_serialization(store,other_tenant,shared=True):
            store.append_event({"tenant_id":tenant,"event_type":"synthetic_accounting_probe","user_id":actor,"payload":{}})
            return True
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(draft)
        try:
            assert entered.wait(10)
            second = pool.submit(revoke)
            assert off_started.wait(5)
            assert not off_done.wait(.25), "off may not acknowledge before prior dispatch releases the scope"
            assert pool.submit(unrelated).result(timeout=5), "separate business and durable append must not deadlock"
            with factory() as store:
                facts, consent = sa.read_snapshot(store,tenant,business)
                assert sa.scoped_settings(consent,business)["sales_ai"]=="on"
                assert not sales.replay(facts).leads[lead.lead_id].followup_suppressed
                assert durable_experiment_owner(store,tenant,business,actor)
        finally:
            release.set()
        first.result(timeout=15)
        assert second.result(timeout=15)["ok"] and off_done.is_set()
    with factory() as store:
        facts, consent = sa.read_snapshot(store,tenant,business)
        if revocation == "owner_off":
            assert sa.scoped_settings(consent,business)["sales_ai"]=="off"
            assert not sa.capture_context(consent,business,"gigachat")
        elif revocation == "lead_optout":
            assert sales.replay(facts).leads[lead.lead_id].followup_suppressed
            assert sa.scoped_settings(consent,business)["sales_ai"]=="on"
        else:
            assert not durable_experiment_owner(store,tenant,business,actor)
            assert sa.scoped_settings(consent,business)["sales_ai"]=="on"
        run(store,handle_sales_pipeline,"ai",lead.lead_id+" | Must not egress",lambda **_: pytest.fail("egress after durable off"))
    assert len(calls)==1


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_effect_scope_lock_blocks_a_distinct_process(tmp_path, backend):
    import subprocess
    import sys
    import time
    from pathlib import Path

    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    path = str(tmp_path / "cross_process.sqlite")
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(path))
    resource = "synthetic-consent-scope-" + uuid4().hex
    ready, acquired = tmp_path / "ready", tmp_path / "acquired"
    code = '''import os
from pathlib import Path
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
store = PostgresEventStore(os.environ["TEST_LOCK_DSN"], enabled=True) if os.environ["TEST_LOCK_BACKEND"] == "postgres" else SqliteEventStore(os.environ["TEST_LOCK_PATH"])
with store:
    Path(os.environ["TEST_LOCK_READY"]).touch()
    with store.serialized_effect(os.environ["TEST_LOCK_RESOURCE"]):
        Path(os.environ["TEST_LOCK_ACQUIRED"]).touch()
'''
    env = {**os.environ,"PYTHONPATH":str(Path(__file__).resolve().parents[3]),"PYTHONNOUSERSITE":"1","TEST_LOCK_BACKEND":backend,"TEST_LOCK_DSN":dsn or "","TEST_LOCK_PATH":path,
           "TEST_LOCK_RESOURCE":resource,"TEST_LOCK_READY":str(ready),"TEST_LOCK_ACQUIRED":str(acquired)}
    process = None
    try:
        with factory() as first, first.serialized_effect(resource):
            process = subprocess.Popen([sys.executable,"-c",code],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            deadline = time.monotonic()+30
            while not ready.exists() and process.poll() is None and time.monotonic()<deadline:
                time.sleep(.025)
            if process.poll() is not None:
                _, errors = process.communicate()
                pytest.fail("second independent process failed: " + errors)
            assert ready.exists(), "second independent process did not connect"
            time.sleep(.3)
            assert process.poll() is None and not acquired.exists()
        _, errors = process.communicate(timeout=15)
        assert process.returncode == 0, errors
        assert acquired.exists()
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate()
