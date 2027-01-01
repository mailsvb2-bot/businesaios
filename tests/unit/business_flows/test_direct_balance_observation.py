import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from application.business_flows.ad_proposals import direct_balance_view
from contracts.event_store import BusinessFactV1
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from interfaces.ads.effects_http_client import EffectsHTTPClient
from interfaces.ads.token_store_adapter import AsyncTokenStoreAdapter
from runtime.ads import connector_wiring as wiring
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from runtime.platform.outbox.ads_token_store_sqlite import SqliteAdsTokenStore
from tests.unit.interfaces.ads.test_vault_ads_token_store import _vault

BASE="/business-workspace/ads/yandex-direct"
KEY=dict(tenant_id="t1",platform="yandex_direct",account_id="b1::acc")


@pytest.fixture
def direct(monkeypatch,tmp_path):
    # Master and encrypted key store must have the same per-case lifetime.
    monkeypatch.setenv("BUSINESAIOS_DATA_DIR", str(tmp_path / "runtime-data"))
    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_BACKEND", "file")
    monkeypatch.delenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_B64", raising=False)
    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH", str(tmp_path / "master.key"))
    monkeypatch.setenv("BAI_ADS_PER_CONNECTION_READINESS_ENABLED","1")
    monkeypatch.setenv("BAI_AD_SPEND_PROVIDER_ENABLED","1")
    monkeypatch.setenv("BAI_AD_SPEND_MUTATIONS_ENABLED","0")
    ws=SqliteAdsTokenStore(tmp_path/"tokens.sqlite",vault=_vault(tmp_path))
    async_store=AsyncTokenStoreAdapter(ws)
    asyncio.run(async_store.put(**KEY,token={"access_token":"synthetic-balance-secret","expires_in":600}))
    transport=wiring.DirectAdProviderTransport(read_service=None,gateway=None,tokens=async_store,http=EffectsHTTPClient(),
        idempotency_store=None,staging_dir=tmp_path/"staging")
    monkeypatch.setitem(wiring._AD_PROVIDER_TRANSPORTS,"t1",transport)
    calls=[]
    body=['{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":901.70,"Currency":"RUB","Email":"private@example.invalid"}]}}']
    def post(**kw):
        calls.append(kw)
        return SimpleNamespace(status=200,json={"deliberately":"do not use parsed float"},text=body[0])
    monkeypatch.setattr("interfaces.ads.effects_http_client.http_post",post)
    return transport,ws,calls,body


def request(transport, account="acc",business="b1"):
    return transport(action="read_account_balance",params={"business_id":business,"account_id":account},tenant_id="t1",idempotency_key="")


def test_sealed_live4_exact_decimal_and_scope(direct):
    transport,store,calls,body=direct
    out=request(transport)
    assert out["status"]=="verified" and out["balance_minor"]==90170 and out["currency"]=="RUB" and out["provider_account_id"]==42
    assert len(calls)==1 and calls[0]["url"]=="https://api.direct.yandex.ru/live/v4/json/"
    assert calls[0]["data"]=={"method":"AccountManagement","param":{"Action":"Get","SelectionCriteria":{"Logins":["acc"]}},
        "token":"synthetic-balance-secret","locale":"ru"}
    assert calls[0]["exact_response"] is True and calls[0]["timeout_s"]==10
    assert "private@example.invalid" not in repr(out) and "synthetic-balance-secret" not in repr(out)
    calls.clear()
    assert not request(transport,business="b2")["ok"] and not calls
    assert not request(transport,account="foreign")["ok"] and not calls
    asyncio.run(transport.tokens.put(**{**KEY,"account_id":"b2::acc"},token={"access_token":"other","expires_in":600}))
    assert not request(transport)["ok"] and not calls
    store.delete(**{**KEY,"account_id":"b2::acc"})
    store.delete(**KEY)
    assert not request(transport)["ok"] and not calls


@pytest.mark.parametrize("body",[
    '{"error_code":53}',
    '{"data":{"Accounts":[]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"other","Amount":1,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":1.001,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":true,"Login":"acc","Amount":1,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":NaN,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":1,"Amount":2,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":1e1000,"Currency":"RUB"}]}}',
    '{"data":{"Accounts":[{"AccountID":42,"Login":"acc","Amount":"1.0","Currency":"RUB"}]}}',
    '{"data":{"ActionsResult":[{"Errors":[1]}],"Accounts":[{"AccountID":42,"Login":"acc","Amount":1,"Currency":"RUB"}]}}',
])
def test_bad_proof_never_returns_balance(direct,body):
    transport,_,_,reply=direct
    reply[0]=body
    result=request(transport)
    assert not result["ok"] and "balance_minor" not in result


def test_revoke_token_while_provider_reply_in_flight(direct,monkeypatch):
    transport,store,_,body=direct
    def revoked(**kw):
        store.delete(**KEY)
        return SimpleNamespace(status=200,json=None,text=body[0])
    monkeypatch.setattr("interfaces.ads.effects_http_client.http_post",revoked)
    assert not request(transport)["ok"]


@pytest.mark.parametrize("scenario",("funding","assessment"))
def test_signed_owner_http_executor_sqlite_and_revocation(tmp_path,monkeypatch,direct,scenario):
    from adapters.api.fastapi.dependencies import FastAPIBootResult, FastAPIDependencyContainer
    from adapters.api.fastapi.router_adapter import create_api_router
    from application.decisioning.authenticated_command import AuthenticatedDecisionCommandBinding
    from bootstrap.governance_execution_boot import build_default_governance_execution_guard
    from core.actions.catalog import build_schema_registry
    from core.ai.policy_registry import PolicyRegistry
    from core.events.log import EventLog
    from core.safety.operational.runtime_bootstrap import resolve_operational_safety_runtime
    from core.security.keyring import Keyring
    from kernel.world_state import WorldStateV1
    from observability.metrics import InMemoryMetrics
    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive
    from observability.platform.snapshot_store.sqlite_snapshot_store import SqliteSnapshotStore
    from runtime._internal.effects_domains.marketing import MarketingEffectsMixin
    from runtime.execution.executor_state import RuntimeExecutorInfra
    from runtime.executor import RuntimeExecutor
    from runtime.guard import RuntimeGuard
    from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
    from runtime.handlers import ActionHandlerRegistry
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger
    from runtime.platform.outbox.sqlite_outbox import SqliteOutbox
    from tenancy.tenant_policy_store import InMemoryTenantPolicyStore
    from tenancy.tenant_quota_guard import TenantQuotaGuard
    from tenancy.tenant_registry import InMemoryTenantRegistry
    monkeypatch.setenv("BUSINESAIOS_OBSERVABILITY_DATA_DIR", str(tmp_path / "observability"))
    monkeypatch.setenv("BUSINESAIOS_ACTION_AUDIT_LOG_PATH", str(tmp_path / "observability" / "action-audit.jsonl"))
    monkeypatch.setenv("BUSINESAIOS_API_IDEMPOTENCY_PATH",str(tmp_path/"api-idem.sqlite3"))
    monkeypatch.setenv("BUSINESAIOS_OPERATIONAL_BUDGET_LEDGER",str(tmp_path/"operational-budget.json"))
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED","1")
    transport, token_store, calls, body = direct
    path=str(tmp_path/"events.sqlite")
    with SqliteEventStore(path) as store, SqliteLedger(str(tmp_path/"ledger.sqlite")) as ledger:
        store.append_event(BusinessFactV1("org-b1","t1","b1","organization.created","b1",1,1,"test",{"name":"b1"}).as_event())
        def grant(enabled):
            store.append_event({"tenant_id":"t1","user_id":"admin","source":"test","event_type":"admin_role_set",
                "timestamp_ms":int(datetime.now(UTC).timestamp()*1000)-(1000 if enabled else 0),
                "payload":{"target_user_id":"owner","role":"owner","business_id":"b1","enabled":enabled}})
        grant(True)
        keys=ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path/"api-keys.json",pepper="balance-fixture"))
        auth=AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=keys),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path/"audit.jsonl").api_surface_guard)
        headers={"X-API-Key":keys.issue_owner_session(tenant_id="t1",business_id="b1",subject="owner")[1]}
        foreign={"X-API-Key":keys.issue_owner_session(tenant_id="t1",business_id="b2",subject="owner")[1]}
        keyring=Keyring({"fixture":{"secret":b"synthetic-direct-balance-signing-key"}},"fixture")
        class DiskOwner:
            def __init__(self, factory, path):
                self.factory, self.path = factory, path

            def put(self, *args):
                with self.factory(str(self.path), tenant_id="t1") as owner:
                    return owner.put(*args)

            def get(self, *args):
                with self.factory(str(self.path), tenant_id="t1") as owner:
                    return owner.get(*args)

        snapshots = DiskOwner(SqliteSnapshotStore, tmp_path / "snapshots.sqlite")
        archive = DiskOwner(SqliteDecisionArchive, tmp_path / "archive.sqlite")
        class DiskOutbox:
            # A real SQLite outbox handle per call; TestClient invokes ASGI in
            # another thread, so never share SQLite's thread-bound connection.
            def __getattr__(self, name):
                if not callable(getattr(SqliteOutbox, name, None)):
                    raise AttributeError(name)
                def call(*args, **kwargs):
                    with SqliteOutbox(str(tmp_path / "outbox.sqlite")) as outbox:
                        return getattr(outbox, name)(*args, **kwargs)
                return call
        outbox = DiskOutbox()
        def world(context, payload):
            return WorldStateV1(schema_version=1, user={"id": context.actor_id}, session={"source": "authenticated_api"},
                product={}, economy={}, timestamp_ms=int(datetime.now(UTC).timestamp()*1000), tenant_id=context.tenant_id, user_id=context.actor_id, meta={"business_id": payload.get("business_id", "")})
        binding=AuthenticatedDecisionCommandBinding(keyring=keyring, world_state_provider=world, snapshot_store=snapshots)
        events=EventLog(store,tenant="t1")
        guard=RuntimeGuard(keyring,ledger,build_schema_registry(),event_log=events)
        fx=MarketingEffectsMixin()
        fx.event_log=events
        fx.ad_provider_transport=transport
        handlers=ActionHandlerRegistry()
        handlers.register("business_admin@v1",lambda payload, effects, env:handle_business_admin(payload,fx,env,event_store=store))
        executor=RuntimeExecutor(guard,handlers,events,policy_registry=PolicyRegistry(), snapshot_store=snapshots, decision_archive=archive,
            operational_budget_service=resolve_operational_safety_runtime(default_root=tmp_path / "operational").service,
            runtime_infra=RuntimeExecutorInfra(event_store=store, snapshot_store=snapshots, decision_archive=archive, ledger=ledger, outbox=outbox, reliability_base_dir=str(tmp_path / "executor-reliability")))
        executor._governance_execution_guard = build_default_governance_execution_guard()

        from copy import deepcopy

        from application.decisioning.authenticated_command import authorize_authenticated_command
        from boot.runtime_service_contracts import execute_authenticated_runtime_action
        from bootstrap.authenticated_runtime_dispatch import AuthenticatedTenantRuntimeDispatch
        dispatch = AuthenticatedTenantRuntimeDispatch(event_store=store)
        monkeypatch.setattr(dispatch,"direct_transport",wiring.registered_ad_provider_transport)
        receipts = {}
        def synthetic_child(*, tenant_id, envelope):
            assert tenant_id == "t1"
            # Same signed RuntimeExecutor, canonical child projection and parent readback;
            # provider network is substituted only by the synthetic connection fixture.
            result = execute_authenticated_runtime_action(envelope, executor=executor,
                authority=lambda candidate: authorize_authenticated_command(candidate, event_store=store))
            receipts[envelope.decision.payload["action_id"]] = (envelope, deepcopy(result))
            return result
        monkeypatch.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", synthetic_child)

        class Service:
            event_store=store
            def execute_action(self,action,**kw):
                return dispatch.execute(action)
            def startup_audit_events(self):return ()
        service=Service()
        container=FastAPIDependencyContainer(boot_result=FastAPIBootResult(runtime=SimpleNamespace(metrics=InMemoryMetrics()),decision_application=service),
            tenant_registry=InMemoryTenantRegistry(),tenant_policy_store=InMemoryTenantPolicyStore(),
            tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),api_auth_bundle=auth,authenticated_decision_command_binding=binding)
        app,router=FastAPI(),APIRouter()
        register_business_workspace_acquisition_routes(router=router,auth_bundle=auth,event_store=store)
        app.include_router(router)
        app.include_router(create_api_router(application_service=service,dependency_container=container))
        client=TestClient(app,base_url="https://owner.example")
        assert client.get(BASE,headers=headers).json()["account_balances"]["acc"]["state"]=="not_observed"
        payload={"tenant_id":"t1","business_id":"b1","user_id":"owner","channel":"web","op":"ad_balance","arg":"acc"}
        command={"action_type":"business_admin@v1","payload":payload}
        def submit(id, *, h=headers, cmd=command):
            return client.post("/actions/execute",headers={**h,"X-Action-ID":id,"X-Idempotency-Key":id},json=cmd)
        import json
        if scenario == "assessment":
            _assert_signed_assessment(client,submit,payload,headers,foreign,monkeypatch,transport,store,path,body,grant)
            return
        budget_url = "/business-workspace/ads/budget"
        def budget_cmd(op, args):
            return {"action_type": "business_admin@v1", "payload": {**payload, "op": op, "arg": json.dumps(args)}}
        def budget_request(key, op, args):
            return submit(key, cmd=budget_cmd(op, args))
        limits = {"daily": 100, "weekly": 200, "monthly": 300, "total": 400}
        local = {"scope": "BUSINESS:", "revision": 0, "currency": "RUB", "timezone": "Europe/Moscow", "limits": limits, "emergency_stop": False}
        result = budget_request("budget-set", "ad_budget_set", local)
        assert result.json()["status"] == "verified", result.text
        assert client.get(budget_url, headers=headers).json()["policies"]["BUSINESS:"]["limits"] == limits
        budget_envelope,budget_sealed=receipts["budget-set"]
        for changes in ({"budget_result":{**budget_sealed["details"]["budget_result"],"revision":True}},
                        {"financial_write_authorized":True},
                        {"verification":{**budget_sealed["details"]["verification"],"verified":False}}):
            forged={**budget_sealed,"details":{**budget_sealed["details"],**changes}}
            with monkeypatch.context() as m:
                m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: forged)
                assert dispatch.execute(budget_envelope)["status"]=="unverified"
        assert budget_request("budget-set", "ad_budget_set", local).json() == result.json()
        assert budget_request("budget-stale", "ad_budget_set", local).json()["status"] == "blocked"
        hold = {"scope": "BUSINESS:", "revision": 1, "reservation_id": "local-one", "currency": "RUB", "amount_minor": 10}
        r = budget_request("budget-hold", "ad_budget_hold", hold)
        assert r.json()["status"] == "verified", r.text
        release = {"scope": "BUSINESS:", "revision": 2, "reservation_id": "local-one"}
        r = budget_request("budget-release", "ad_budget_release", release)
        assert r.json()["status"] == "verified", r.text
        view = client.get(budget_url, headers=headers).json()
        assert view["revision"] == 3 and view["reservations"]["local-one"]["status"] == "released" and view["available_minor"] is None
        assert submit("foreign-budget", h=foreign, cmd=budget_cmd("ad_budget_set", local)).status_code == 403
        from tests.unit.business_flows.test_ad_budget_provider_reports import today, wire_http
        with monkeypatch.context() as m:
            report_calls = wire_http(SimpleNamespace(transport=transport), m)
            report = {"scope": "BUSINESS:", "revision": 3, "account_id": "acc", "campaign_id": 7, "report_date": today()}
            assert budget_request("forged-cost", "ad_budget_sync", {**report, "cost_micros": 1}).json()["status"] == "blocked"
            assert not report_calls
            r = budget_request("budget-sync", "ad_budget_sync", report)
            assert r.json()["status"] == "verified", r.text
            assert len(report_calls) == 2
            assert client.get(budget_url, headers=headers).json()["observed_cost_micros"]["RUB"]["daily"] == "123456789"
        assert not calls
        response=submit("balance-one")
        assert response.status_code==200,response.text
        assert response.json()["status"]=="verified",response.text
        assert len(calls)==1
        view=client.get(BASE,headers=headers).json()["account_balances"]["acc"]
        assert view["state"]=="historical_observation" and view["balance_minor"]==90170
        assert submit("balance-one").json()==response.json() and len(calls)==1
        envelope, sealed = receipts["balance-one"]
        assert sealed["status"] == "verified" and sealed["details"]["balance"]["balance_minor"] == 90170
        for changes in ({"balance":{**sealed["details"]["balance"],"balance_minor":1}},
                        {"verification":{**sealed["details"]["verification"],"external_refs":["forged"]}},
                        {"correlation_id":"wrong"}):
            forged = {**sealed,"details":{**sealed["details"],**changes}}
            with monkeypatch.context() as m:
                m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: forged)
                assert dispatch.execute(envelope)["status"]=="unverified"
        with monkeypatch.context() as m:
            m.delitem(wiring._AD_PROVIDER_TRANSPORTS,"t1")
            m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: sealed)
            assert dispatch.execute(envelope)["status"]=="unverified"
        real_version=transport.credential_version
        versions_seen=[]
        async def changed_version(*args):
            versions_seen.append(True)
            return await real_version(*args) if len(versions_seen)==1 else "rotated-during-parent-readback"
        with monkeypatch.context() as m:
            m.setattr(transport,"credential_version",changed_version)
            m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: sealed)
            assert dispatch.execute(envelope)["status"]=="unverified"
        assert len(versions_seen)==2 and len(calls)==1
        assert submit("foreign",h=foreign).status_code==403
        assert not client.get(BASE,headers=foreign).json().get("account_balances")
        # Actual signed HTTP -> RuntimeGuard -> existing admin owner -> durable funding CAS.
        def funding_command(op, arg):
            return {"action_type":"business_admin@v1","payload":{**payload,"op":op,"arg":arg}}
        def funding_request(id, **changes):
            arg={"scope":"OFFERING:of1","account_id":"acc","amount_minor":1700,"currency":"RUB","request_key":"request-one",**changes}
            return submit(id,cmd=funding_command("ad_funding_handoff",json.dumps(arg)))
        for fact in ({"step":"direction_created","direction_id":"d1","title":"Repair","description":""},
                     {"step":"offering_created","offering_id":"of1","direction_id":"d1","format":"individual","title":"Service","description":""}):
            store.append_event({"tenant_id":"t1","user_id":"owner","source":"test","event_type":"business_admin@v1","timestamp_ms":10,
                                "payload":{**fact,"business_id":"b1"}})
        # Generic business facts cannot establish funding authority (only sealed CAS+receipt can).
        store.append_event({"tenant_id":"t1","user_id":"owner","source":"ads.funding_local","event_type":"business_admin@v1","timestamp_ms":10,
            "event_id":"forged","payload":{"business_id":"b1","step":"ad_funding_currency","currency":"RUB","account_id":"acc"}})
        assert funding_request("unverified").json()["status"]=="blocked"
        assert len(calls)==1
        def currency_reply(**kw):
            calls.append(kw)
            return SimpleNamespace(status=200,json=None,text='{"result":{"Clients":[{"Login":"acc","ClientId":42,"Currency":"RUB"}]}}')
        monkeypatch.setattr("interfaces.ads.effects_http_client.http_post",currency_reply)
        with monkeypatch.context() as m:
            for i, (status,text) in enumerate(((500,'{"result":{"Clients":[{"Login":"acc","ClientId":42,"Currency":"RUB"}]}}'),(200,'{"result":{"Clients":[{"Login":"acc","ClientId":42,"Currency":"USD","Currency":"RUB"}]}}'))):
                m.setattr("interfaces.ads.effects_http_client.http_post",lambda **kw:SimpleNamespace(status=status,json=None,text=text))
                assert submit(f"bad-currency-{i}",cmd=funding_command("ad_funding_check","acc")).json()["status"]=="blocked"
        r=submit("currency-one",cmd=funding_command("ad_funding_check","acc"))
        assert r.json()["status"]=="verified",r.text
        assert len(calls)==2 and calls[-1]["url"].endswith("/clients") and calls[-1]["exact_response"] is True
        assert client.get(BASE,headers=headers).json()["funding_accounts"]["acc"]["currency"]=="RUB"
        currency_envelope,currency_sealed = receipts["currency-one"]
        with monkeypatch.context() as m:
            m.delitem(wiring._AD_PROVIDER_TRANSPORTS,"t1")
            m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: currency_sealed)
            assert dispatch.execute(currency_envelope)["status"]=="unverified"
        handoff=funding_request("funding-one")
        assert handoff.json()["status"]=="verified",handoff.text
        assert handoff.json()["details"]["provider_payment_initiated"] is False and handoff.json()["details"]["credited"] is False
        from application.business_flows.ad_proposals import verify_ad_funding_readback
        handoff_envelope,handoff_sealed=receipts["funding-one"]
        altered=dict(handoff_envelope.decision.payload)
        resolver = wiring.registered_ad_provider_transport
        assert verify_ad_funding_readback(store,"t1","b1","owner",altered,handoff_sealed["details"],direct_resolver=resolver)
        assert not verify_ad_funding_readback(store,"t1","b1","owner",altered,handoff_sealed["details"])
        for changes in ({"scope":"BUSINESS:"},{"amount_minor":1800},{"account_id":"other"},{"request_key":"different"}):
            params=json.loads(altered["arg"])
            assert not verify_ad_funding_readback(store,"t1","b1","owner",{**altered,"arg":json.dumps({**params,**changes})},handoff_sealed["details"],direct_resolver=resolver)
        with monkeypatch.context() as m:
            forged={**handoff_sealed,"details":{**handoff_sealed["details"],"credited":True}}
            m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: forged)
            assert dispatch.execute(handoff_envelope)["status"]=="unverified"
        result=client.get(BASE,headers=headers).json()
        rows=result["funding_history"]
        assert len(rows)==1 and rows[0]["manual_cabinet_url"]=="https://direct.yandex.ru/" and rows[0]["credited_amount_minor"] is None
        assert "credential_version" not in repr(result) and "synthetic-balance-secret" not in repr(result)
        assert funding_request("funding-one").json()==handoff.json()
        assert funding_request("funding-replay").json()["status"]=="verified"
        assert len(client.get(BASE,headers=headers).json()["funding_history"])==1
        assert funding_request("funding-conflict",amount_minor=1800).json()["status"]=="blocked"
        assert funding_request("wrong-currency",currency="USD",request_key="another").json()["status"]=="blocked"
        assert funding_request("wrong-scope",scope="OFFERING:foreign",request_key="another").json()["status"]=="blocked"
        assert len(calls)==2
        from datetime import timedelta

        from application.business_flows import automation_policy
        real_ts = automation_policy.ts
        with monkeypatch.context() as m:
            now=real_ts()+timedelta(seconds=301)
            m.setattr(automation_policy,"ts",lambda value=None:now if value is None else real_ts(value))
            assert not client.get(BASE,headers=headers).json()["funding_history"][0]["manual_cabinet_url"]
            assert funding_request("stale-proof",request_key="new").json()["status"]=="blocked"
        store.append_event({"tenant_id":"t1","user_id":"owner","source":"test","event_type":"business_admin@v1","timestamp_ms":100,
            "payload":{"business_id":"b1","step":"offering_archived","offering_id":"of1"}})
        assert not client.get(BASE,headers=headers).json()["funding_history"][0]["manual_cabinet_url"]
        assert funding_request("archived-scope",request_key="new").json()["status"]=="blocked"
        store.append_event({"tenant_id":"t1","user_id":"owner","source":"test","event_type":"business_admin@v1","timestamp_ms":200,
            "payload":{"business_id":"b1","step":"offering_restored","offering_id":"of1"}})
        assert client.get(BASE,headers=headers).json()["funding_history"][0]["manual_cabinet_url"]
        with SqliteEventStore(path) as second:
            from application.business_flows.ad_proposals import funding_view
            from contracts.product_contract import CommercialScope
            version=asyncio.run(transport.credential_version("t1","b1","acc"))
            restarted=funding_view(second,CommercialScope("t1","b1","BUSINESS"),"owner",{"acc":version})
            assert restarted["funding_history"]==client.get(BASE,headers=headers).json()["funding_history"]
            assert not funding_view(second,CommercialScope("t1","b1","BUSINESS"),"other",{"acc":version})["funding_history"]
        asyncio.run(transport.tokens.put(**KEY,token={"access_token":"replacement","expires_in":600}))
        assert not client.get(BASE,headers=headers).json()["funding_history"][0]["manual_cabinet_url"]
        assert funding_request("funding-one").json()["status"]=="unverified"
        with monkeypatch.context() as m:
            m.setattr("bootstrap.authenticated_runtime_dispatch.execute_authenticated_tenant_worker", lambda **kw: currency_sealed)
            assert dispatch.execute(currency_envelope)["status"]=="unverified"
        assert funding_request("new-credential",request_key="new").json()["status"]=="blocked"
        assert len(calls)==2
        def revoke_during_read(**kw):
            calls.append(kw)
            grant(False)
            return SimpleNamespace(status=200,json=None,text=body[0])
        monkeypatch.setattr("interfaces.ads.effects_http_client.http_post",revoke_during_read)
        assert submit("revocation-race").json()["status"]=="blocked" and len(calls)==3
        assert submit("revoked").status_code==403 and len(calls)==3
        assert submit("balance-one").status_code==403 and len(calls)==3
        assert "account_balances" not in client.get(BASE,headers=headers).json()
        token_store.delete(**KEY)
        assert "synthetic-balance-secret" not in repr(view)
    with SqliteEventStore(path) as restarted:
        result=direct_balance_view(restarted,tenant_id="t1",business_id="b1",accounts=["acc"])
        assert result["acc"]["balance_minor"]==90170
        assert direct_balance_view(restarted,tenant_id="t2",business_id="b1",accounts=["acc"])["acc"]["state"]=="not_observed"

def _assert_signed_assessment(client,submit,payload,headers,foreign,monkeypatch,transport,store,path,body,grant):
    import json
    def funding_command(op, arg):
        return {"action_type":"business_admin@v1","payload":{**payload,"op":op,"arg":arg}}
    # Strict account-wide readiness is independent of partial campaign/day costs.
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    end=datetime.now(ZoneInfo("Europe/Moscow")).date()-timedelta(days=1)
    days=[(end-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
    week_text="Date\tCost\n"+"\n".join(day+"\t1000000" for day in days)+"\n"
    assess_calls=[]
    def assessment_reply(**kw):
        assess_calls.append(kw)
        if kw["url"].endswith("/clients"):
            return SimpleNamespace(status=200,json=None,text='{"result":{"Clients":[{"Login":"acc","ClientId":42,"Currency":"RUB"}]}}')
        if kw["url"].endswith("/reports"):
            return SimpleNamespace(status=200,json=None,text=week_text)
        return SimpleNamespace(status=200,json=None,text=body[0])
    def assess(id, **changes):
        args={"account_id":"acc","currency":"RUB","target_minor":100000,**changes}
        return submit(id,cmd=funding_command("ad_funding_assess",json.dumps(args)))
    with monkeypatch.context() as m:
        m.setattr("interfaces.ads.effects_http_client.http_post",assessment_reply)
        assert not client.get(BASE,headers=headers).json()["funding_assessments"]
        assert assess("forged-assessment",balance_minor=0).json()["status"]=="blocked" and not assess_calls
        full=week_text
        week_text="Date\tCost\n"+"\n".join(day+"\t1000000" for day in days[:-1])+"\n"
        assert assess("partial-week").json()["status"]=="blocked" and len(assess_calls)==3
        assert not client.get(BASE,headers=headers).json()["funding_assessments"]
        assess_calls.clear()
        week_text=full
        receipt=assess("full-week")
        assert receipt.json()["status"]=="verified",receipt.text
        assert len(assess_calls)==3 and all(c["exact_response"] for c in assess_calls)
        request=assess_calls[-1]["data"]["params"]
        assert request["ReportType"]=="ACCOUNT_PERFORMANCE_REPORT" and request["SelectionCriteria"]=={"DateFrom":days[0],"DateTo":days[-1]} and request["IncludeVAT"]=="YES"
        assessment=client.get(BASE,headers=headers).json()["funding_assessments"]["acc"]
        assert assessment["balance_minor"]=="90170" and assessment["spend_micros"]=="7000000" and assessment["target_minor"]=="100000" and assessment["recommended_minor"]=="9830"
        assert assessment["depletion_days"] is None and assessment["readiness"]=="below_owner_target" and "credential_version" not in repr(assessment)
        assert assess("full-week").json()==receipt.json() and len(assess_calls)==3
        assert not client.get(BASE,headers=foreign).json().get("funding_assessments")
        assert submit("foreign-assess",h=foreign,cmd=funding_command("ad_funding_assess",json.dumps({"account_id":"acc","currency":"RUB","target_minor":100000}))).status_code==403
        assert assess("covered-target",target_minor=80000).json()["status"]=="verified"
        assert client.get(BASE,headers=headers).json()["funding_assessments"]["acc"]["recommended_minor"]=="0"
        assert assess("no-target",target_minor=None).json()["status"]=="verified"
        assert client.get(BASE,headers=headers).json()["funding_assessments"]["acc"]["recommended_minor"] is None
        assert assess("wrong-assessment-currency",currency="USD").json()["status"]=="blocked"
        final_assessment=assess("final-assessment")
        assert final_assessment.json()["status"]=="verified",final_assessment.text

    from application.business_flows import automation_policy
    from application.business_flows.ad_proposals import funding_view
    from contracts.product_contract import CommercialScope
    real_ts=automation_policy.ts
    with monkeypatch.context() as m:
        now=real_ts()+timedelta(seconds=301)
        m.setattr(automation_policy,"ts",lambda value=None:now if value is None else real_ts(value))
        assert not client.get(BASE,headers=headers).json()["funding_assessments"]
        assert assess("final-assessment").json()["status"]=="unverified"
    with SqliteEventStore(path) as second:
        version=asyncio.run(transport.credential_version("t1","b1","acc"))
        scope=CommercialScope("t1","b1","BUSINESS")
        assert funding_view(second,scope,"owner",{"acc":version})["funding_assessments"]==client.get(BASE,headers=headers).json()["funding_assessments"]
        assert not funding_view(second,scope,"other",{"acc":version})["funding_assessments"]
    asyncio.run(transport.tokens.put(**KEY,token={"access_token":"replacement","expires_in":600}))
    assert not client.get(BASE,headers=headers).json()["funding_assessments"]
    def revoke_during_read(**kw):
        if kw["url"].endswith("/reports"):
            grant(False)
        return assessment_reply(**kw)
    with monkeypatch.context() as m:
        m.setattr("interfaces.ads.effects_http_client.http_post",revoke_during_read)
        before=len(assess_calls)
        assert assess("assessment-revocation-race").json()["status"]=="blocked"
        assert len(assess_calls)==before+3
        assert "funding_assessments" not in client.get(BASE,headers=headers).json()


def test_exact_response_blocks_all_redirects_and_limits_payload(monkeypatch):
    from runtime._internal import http_transport as http

    captured={}
    class Base:
        def redirect_request(self,*a):raise AssertionError("must never follow even same origin")
    class Module:
        HTTPRedirectHandler=Base
        @staticmethod
        def build_opener(handler):
            captured["handler"]=handler
            return SimpleNamespace(open=lambda *_a,**_k:None)
    with monkeypatch.context() as m:
        m.setattr(http,"_urllib_request",lambda:Module)
        http._authenticated_urlopen("https://api.direct.yandex.ru/live/v4/json/",exact_response=True)
        for url in ("https://api.direct.yandex.ru/live/v4/other","https://foreign.invalid/"):
            with pytest.raises(Exception,match="redirect_blocked"):
                captured["handler"].redirect_request(None,None,302,"redirect",{},url)

    class TooBig:
        status=200
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read(self,limit):
            assert limit==65537
            return b"x"*limit
    result=http.sync_request(method="POST",url="https://api.direct.yandex.ru/live/v4/json/",exact_response=True,
                             opener=lambda *_a,**_k:TooBig())
    assert result.error_kind=="transport_error" and not result.text


def test_identity_conflict_preserves_both_immutable_rows(tmp_path):
    from application.business_flows.ad_proposals import record_direct_balance
    with SqliteEventStore(str(tmp_path/"identity.sqlite")) as store:
        report=dict(status="verified",provider="yandex_direct",tenant_id="t1",business_id="b1",account_id="acc",
            provider_account_id=42,balance_minor=0,currency="RUB",observed_at=datetime.now(UTC).isoformat(),credential_version="a"*64)
        first=record_direct_balance(store,tenant_id="t1",business_id="b1",actor="owner",account="acc",report=report,decision_id="a",correlation_id="c")
        assert first["ok"]
        with pytest.raises(RuntimeError):
            record_direct_balance(store,tenant_id="t1",business_id="b1",actor="owner",account="acc",report={**report,"provider_account_id":43},decision_id="b",correlation_id="c")
        assert direct_balance_view(store,tenant_id="t1",business_id="b1",accounts=["acc"])["acc"]=={"state":"account_identity_conflict","balance_minor":None}


def test_funding_concurrent_same_key_has_one_immutable_receipt(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from application.business_flows.ad_proposals import funding_view, record_funding_currency, record_funding_intent
    from contracts.product_contract import CommercialScope

    path=str(tmp_path/"funding-concurrent.sqlite")
    scope=CommercialScope("t1","b1","BUSINESS")
    version="a"*64
    now=datetime.now(UTC).isoformat()
    report={"status":"verified","provider":"yandex_direct","tenant_id":"t1","business_id":"b1","account_id":"acc",
            "provider_account_id":42,"currency":"RUB","observed_at":now,"credential_version":version}
    args={"account_id":"acc","amount_minor":1700,"currency":"RUB","request_key":"same"}
    with SqliteEventStore(path) as store:
        record_funding_currency(store,scope,"owner",report,version,"currency","currency-correlation")
    barrier=Barrier(2)
    def request(index):
        with SqliteEventStore(path) as store:
            barrier.wait(timeout=5)
            result=record_funding_intent(store,scope,"owner","BUSINESS:",args,version,f"decision-{index}",f"corr-{index}")
            return result["router_evidence"]["external_refs"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first,second=pool.map(request,range(2))
    assert first==second and len(first)==1
    with SqliteEventStore(path) as restarted:
        history=funding_view(restarted,scope,"owner",{"acc":version})["funding_history"]
        assert len(history)==1 and history[0]["receipt_id"]==first[0] and history[0]["credited_amount_minor"] is None


def _account_readiness_fixture(direct, monkeypatch, *, status=200, mode="exact", client_currency="RUB", rotate=False):
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    transport,store,calls,body=direct
    end=datetime.now(ZoneInfo("Europe/Moscow")).date()-timedelta(days=1)
    days=[(end-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
    rows=[day+"\t1000000" for day in days]
    if mode=="missing":
        rows=rows[:-1]
    elif mode=="duplicate":
        rows[-1]=rows[0]
    elif mode=="future":
        rows[-1]=(end+timedelta(days=1)).isoformat()+"\t0"
    elif mode=="negative":
        rows[-1]=days[-1]+"\t-1"
    elif mode=="no-rows":
        rows=[]
    def post(**kw):
        calls.append(kw)
        if kw["url"].endswith("/clients"):
            return SimpleNamespace(status=200,json=None,text='{"result":{"Clients":[{"Login":"acc","ClientId":77,"Currency":"'+client_currency+'"}]}}')
        if kw["url"].endswith("/reports"):
            if rotate:
                store.delete(**KEY)
            return SimpleNamespace(status=status,json=None,text="Date\tCost\n"+"\n".join(rows)+"\n")
        return SimpleNamespace(status=200,json=None,text=body[0])
    monkeypatch.setattr("interfaces.ads.effects_http_client.http_post",post)
    return transport, calls


def test_exact_account_week_shared_account_identity_is_distinct_from_client(direct, monkeypatch):
    transport,calls=_account_readiness_fixture(direct,monkeypatch)
    out=transport(action="read_account_funding_readiness",params={"business_id":"b1","account_id":"acc"},tenant_id="t1",idempotency_key="")
    assert out["status"]=="verified" and out["client_id"]==77 and out["provider_account_id"]==42
    assert out["balance_minor"]==90170 and out["spend_micros"]==7000000 and len(calls)==3
    assert all(c["exact_response"] for c in calls)
    assert not calls[-1]["data"]["params"]["SelectionCriteria"].get("Filter")
    assert "synthetic-balance-secret" not in repr(out)


@pytest.mark.parametrize("status,mode,currency,rotate",[(202,"exact","RUB",False),(302,"exact","RUB",False),(500,"exact","RUB",False),
    (200,"missing","RUB",False),(200,"duplicate","RUB",False),(200,"future","RUB",False),(200,"negative","RUB",False),(200,"no-rows","RUB",False),
    (200,"exact","USD",False),(200,"exact","RUB",True)])
def test_account_week_readiness_fails_closed(direct,monkeypatch,status,mode,currency,rotate):
    transport,calls=_account_readiness_fixture(direct,monkeypatch,status=status,mode=mode,client_currency=currency,rotate=rotate)
    out=transport(action="read_account_funding_readiness",params={"business_id":"b1","account_id":"acc"},tenant_id="t1",idempotency_key="")
    assert not out["ok"] and "spend_micros" not in out and "balance_minor" not in out
    assert len(calls)==(2 if currency=="USD" else 3)
