"""Canonical role revocation orders signed CRM mutation without provider egress."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.decisioning.authenticated_command import durable_experiment_owner
from application.lead.projector import LeadProjector
from application.lead.registry import LeadRegistry
from application.organization.registry import OrganizationRegistry
from core.events.log import EventLog
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime._internal.effects_domains import admin_state_support
from runtime.handler_impl.domains.admin_ops import _crm_lead_work
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("first", ["revoke", "work"])
def test_role_revocation_and_crm_lead_mutation_share_authorization_lock(tmp_path, monkeypatch, backend, first):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(str(tmp_path/"events.sqlite")))
    monkeypatch.setenv("BAI_LEAD_WORK_ENABLED","1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED","1")
    tenant,business,actor = "crm-auth-race-"+uuid4().hex,"b","owner"
    scope = {"tenant_id":tenant,"business_id":business}
    idem = InMemoryIdempotencyStore()
    with factory() as store:
        OrganizationRegistry(event_store=store,idempotency_store=idem).create(**scope,organization_id=business,idempotency_key="org")
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin",
            "payload":{"business_id":business,"target_user_id":actor,"role":"owner","enabled":True}})
        lead = LeadRegistry(event_store=store,idempotency_store=idem).create(**scope,lead_id="lead",idempotency_key="seed",status="qualified",occurred_at_ms=1000)
    entered, release, second_started, second_done = Event(), Event(), Event(), Event()
    def hold():
        entered.set()
        assert release.wait(15)
    if first=="revoke":
        original = admin_state_support.emit_toggle_event
        def held(*args,**kwargs):
            hold()
            return original(*args,**kwargs)
        monkeypatch.setattr(admin_state_support,"emit_toggle_event",held)
    else:
        original = LeadRegistry._persist
        def held(self,*args,**kwargs):
            hold()
            return original(self,*args,**kwargs)
        monkeypatch.setattr(LeadRegistry,"_persist",held)
    def revoke():
        with factory() as store:
            return admin_state_support.perform_admin_toggle(SimpleNamespace(event_store=store),decision_id="revoke",correlation_id="r",
                tenant_id=tenant,admin_id="fixture-root",target_user_id=actor,field_name="role",field_value="owner",enabled=False,
                notify_text=None,notify_reply_markup=None,callback_query_id=None,channel="web",channel_policy=None,
                event_log=EventLog(store,tenant=tenant),scope_business_id=business)
    def work(key="first"):
        with factory() as store:
            arg = json.dumps({"lead_id":lead.lead_id,"expected_updated_at_ms":lead.updated_at_ms,"next_contact_at_ms":2000})
            body = {**scope,"actor_id":actor,"user_id":actor,"channel":"web","op":"crm_next","arg":arg,
                "meta":{"actor_id":actor,"role_ids":["owner"],"authenticated_command":{"source":"authenticated_api","subject":actor,
                        "business_id":business,"principal_kind":"user"}}}
            env = SimpleNamespace(decision=SimpleNamespace(policy_id="authenticated-api-command@v1",decision_id=key,correlation_id=key))
            return _crm_lead_work(body,SimpleNamespace(),env,event_store=store,lead_idempotency_path=str(tmp_path/"claims.jsonl"),
                op="crm_next",arg=arg,send=lambda *a,**kw:pytest.fail("local CRM work must not send"))
    def second():
        second_started.set()
        result = work() if first=="revoke" else revoke()
        second_done.set()
        return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(revoke if first=="revoke" else work)
        try:
            assert entered.wait(10)
            b = pool.submit(second)
            assert second_started.wait(5)
            assert not second_done.wait(.3)
            with factory() as store:
                assert durable_experiment_owner(store,tenant,business,actor)
                assert LeadProjector(store).get(**scope,lead_id=lead.lead_id).updated_at_ms==lead.updated_at_ms
        finally:
            release.set()
        left,right = a.result(timeout=20),b.result(timeout=20)
    assert (left["ok"],right["ok"]) == ((True,False) if first=="revoke" else (True,True))
    with factory() as store:
        assert not durable_experiment_owner(store,tenant,business,actor)
        current=LeadProjector(store).get(**scope,lead_id=lead.lead_id)
        assert current.next_contact_at_ms==(None if first=="revoke" else 2000)
        assert len(LeadProjector(store)._facts(**scope,lead_id=lead.lead_id)) == (1 if first=="revoke" else 2)
    denied=work("after-revocation")
    assert not denied["ok"] and denied["reason"]=="crm_next_owner_required"
