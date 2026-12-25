import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from application.business_flows import ad_spend_guard as sg
from contracts.product_contract import CommercialScope
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

NOW = datetime(2026, 12, 31, 23, 55, tzinfo=UTC)
B = CommercialScope("t1", "b1", "BUSINESS")
D = CommercialScope("t1", "b1", "DIRECTION", direction_id="d1")
O = CommercialScope("t1", "b1", "OFFERING", direction_id="d1", offering_id="o1")


def policy(store, scope, revision, cap, *, stop=False, currency="RUB"):
    return sg.set_budget_policy(store, scope, revision=revision, currency=currency,
        limits={"daily": cap, "weekly": cap*2, "monthly": cap*3, "total": cap*4},
        timezone="Europe/Moscow", emergency_stop=stop)


def hold(store, scope, revision, amount, reference="claim1", now=NOW, currency="RUB"):
    return sg.hold_budget(store, scope, revision=revision, reservation_id=reference,
                          amount_minor=amount, currency=currency, now=now)


def test_atomic_hierarchy_exact_scope_currency_and_revisions(tmp_path):
    with SqliteEventStore(str(tmp_path/"budget.sqlite")) as store:
        policy(store, B, 0, 1000)
        policy(store, D, 1, 400)
        policy(store, O, 2, 300)
        hold(store, O, 3, 250)
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            hold(store, O, 4, 51, "other")
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            hold(store, D, 4, 151, "other")
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            hold(store, B, 4, 751, "other")
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            hold(store, O, 4, 1, "other", currency="USD")
        with pytest.raises(sg.SpendInvariantViolation, match="revision"):
            policy(store, O, 3, 600)
        assert sg.budget_view(store, "t1", "b1")["policies"]["BUSINESS:"]["held_minor"] == 250
        assert sg.budget_view(store, "t1", "b1")["available_minor"] is None
        foreign = CommercialScope("t1", "b2", "BUSINESS")
        policy(store, foreign, 0, 200, currency="USD")
        hold(store, foreign, 1, 200, currency="USD")
        assert sg.budget_view(store, "t1", "b2")["policies"]["BUSINESS:"]["held_minor"] == 200
        assert sg.budget_view(store, "t2", "b1")["policies"] == {}


def test_parallel_claim_is_atomic_and_unknown_survives_restart_and_rollover(tmp_path):
    path = str(tmp_path/"shared.sqlite")
    with SqliteEventStore(path) as store:
        policy(store, B, 0, 100)
    barrier = Barrier(2)
    def contender(reference):
        with SqliteEventStore(path) as store:
            barrier.wait(timeout=10)
            try:
                hold(store, B, 1, 60, reference)
                return reference
            except sg.SpendInvariantViolation:
                return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [pool.submit(contender, key) for key in ("first", "second")]
        winners = [x for x in (a.result(timeout=15), b.result(timeout=15)) if x]
    assert len(winners) == 1
    winner = winners[0]
    with SqliteEventStore(path) as store:
        assert sg.budget_view(store,"t1","b1")["revision"] == 2
        sg.transition_budget_hold(store, B, revision=2, reservation_id=winner, status="unknown")
    with SqliteEventStore(path) as store:
        view = sg.budget_view(store,"t1","b1")
        assert view["reservations"][winner]["status"] == "unknown"
        assert view["confirmed_expenses_minor"] is None and view["available_minor"] is None
        with pytest.raises(sg.SpendInvariantViolation, match="not_releasable"):
            sg.transition_budget_hold(store,B,revision=3,reservation_id=winner,status="released")
        with pytest.raises(sg.SpendInvariantViolation, match="not_releasable"):
            sg.transition_budget_hold(store,B,revision=3,reservation_id=winner,status="unknown")
        with pytest.raises(sg.SpendInvariantViolation, match="exists"):
            hold(store,B,3,1,winner)
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            hold(store,B,3,41,"next-period",NOW+timedelta(days=32))


def test_lower_limit_and_emergency_stop_block_held_before_attempt(tmp_path):
    with SqliteEventStore(str(tmp_path/"budget.sqlite")) as store:
        policy(store,B,0,100)
        hold(store,B,1,80)
        policy(store,B,2,70)
        with pytest.raises(sg.SpendInvariantViolation, match="exceeded"):
            sg.transition_budget_hold(store,B,revision=3,reservation_id="claim1",status="unknown")
        policy(store,B,3,200,stop=True)
        with pytest.raises(sg.SpendInvariantViolation, match="stopped"):
            sg.transition_budget_hold(store,B,revision=4,reservation_id="claim1",status="unknown")
        assert sg.transition_budget_hold(store,B,revision=4,reservation_id="claim1",status="released")["reservation"]["status"] == "released"
        with pytest.raises(sg.SpendInvariantViolation, match="stopped"):
            hold(store,B,5,1,"other")


def test_actual_signed_policy_handler_and_owner_http_readback(tmp_path, monkeypatch):
    from dataclasses import replace

    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_acquisition_routes import (
        register_business_workspace_acquisition_routes,
    )
    from contracts.event_store import BusinessFactV1
    from core.actions.catalog import build_schema_registry
    from core.ai.decision_core import DecisionCore
    from core.ai.policy_registry import PolicyRegistry
    from core.ai.snapshot_store import MemorySnapshotStore
    from core.events.log import EventLog
    from core.policies.selector import PolicySelector
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from core.security.keyring import Keyring
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from runtime.entrypoints.telegram_longpoll import _world_state_from_update
    from runtime.execution.context import execution_business_scope
    from runtime.guard import RuntimeGuard
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
    from runtime.platform.event_store.memory_event_store import MemoryEventStore
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger

    monkeypatch.setenv("TENANT_ID","t1")
    monkeypatch.delenv("ADMIN_USER_IDS",raising=False)
    monkeypatch.delenv("ADMIN_IDS",raising=False)
    path=str(tmp_path/"signed.sqlite")
    preg=PolicyRegistry()
    preg.register(UnifiedTelegramPolicyV3())
    keyring=Keyring({"test":{"secret": b"synthetic-budget-test"}},"test")
    schema=build_schema_registry()
    events=EventLog(MemoryEventStore(),tenant="t1")
    core=DecisionCore(PolicySelector(preg),keyring,schema,MemorySnapshotStore(),events)
    args={"scope":"BUSINESS:","revision":0,"currency":"RUB","timezone":"Europe/Moscow",
          "limits":{"daily":100,"weekly":200,"monthly":300,"total":400},"emergency_stop":False}
    owner="42"
    with SqliteEventStore(path) as store, SqliteLedger(str(tmp_path/"ledger.sqlite")) as ledger:
        store.append_event(BusinessFactV1("org-b1","t1","b1","organization.created","b1",1,1,"test",{"name":"b1"}).as_event())
        def grant(enabled):
            store.append_event({"tenant_id":"t1","user_id":"admin","source":"test","event_type":"admin_role_set",
                "timestamp_ms":2 if enabled else 3,"payload":{"target_user_id":owner,"role":"owner","business_id":"b1","enabled":enabled}})
        grant(True)
        st=_world_state_from_update({"update_id":42,"message":{"message_id":42,"chat":{"id":42},"from":{"id":42},
                "text":"/ad_budget_set "+json.dumps(args,separators=(",",":"))}},transport="longpoll")
        st=replace(st,tenant_id="t1",product={**st.product,"business_id":"b1"},user={**st.user,"roles":["owner"]})
        envelope=core.optimize(st)
        assert envelope.decision.action=="business_admin@v1"
        assert envelope.decision.payload["business_id"]=="b1"
        RuntimeGuard(keyring,ledger,schema,event_log=events).verify(envelope)
        sent=[]
        effects=SimpleNamespace(send_message=lambda **kw:sent.append(kw) or {"ok":True,"router_evidence":{"source":"telegram","message_id":1}})
        with execution_business_scope("b1"):
            result=handle_business_admin(envelope.decision.payload,effects,envelope,event_store=store)
        assert result["ok"] and "Локальная политика" in sent[-1]["text"]
        assert sg.budget_view(store,"t1","b1")["revision"]==1
        key_policy=ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path/"keys.json",pepper="budget-test"))
        key=key_policy.issue_owner_session(tenant_id="t1",business_id="b1",subject=owner)[1]
        foreign=key_policy.issue_owner_session(tenant_id="t1",business_id="b2",subject=owner)[1]
        auth=AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=key_policy),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path/"audit.jsonl").api_surface_guard)
        router,app=APIRouter(),FastAPI()
        register_business_workspace_acquisition_routes(router=router,auth_bundle=auth,event_store=store)
        app.include_router(router)
        client=TestClient(app,base_url="https://owner.example")
        url="/business-workspace/ads/budget"
        assert client.get(url).status_code==401
        assert client.get(url,headers={"X-API-Key":foreign}).status_code==403
        assert client.get(url,headers={"X-API-Key":key}).json()["policies"]["BUSINESS:"]["limits"]["daily"]==100
        grant(False)
        assert client.get(url,headers={"X-API-Key":key}).status_code==403
    with SqliteEventStore(path) as store:
        assert sg.budget_view(store,"t1","b1")["revision"]==1
