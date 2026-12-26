"""Conservative market research hypothesis; real provider adapter fixture, SQLite and owner readback."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from test_public_repository_observation import ProviderFixture, build_client, loop_for, raw, repository, request

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from application.organization.registry import OrganizationRegistry
from core.growth.strategy.service import GrowthStrategyService
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.growth_strategy_generate import handle_growth_strategy_generate
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from storage.evidence_wiring import build_canonical_evidence_store


class FreshProviderFixture(ProviderFixture):
    def execute(self, provider, request):
        return replace(super().execute(provider, request), requested_at=datetime.now(UTC).isoformat())


class NoExternal:
    def __getattr__(self, _name):
        pytest.fail("No paid model or external effect authorized")


def setup(tmp_path, monkeypatch, store):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    evidence_store = build_canonical_evidence_store()
    provider = FreshProviderFixture(raw(repository()))
    first = loop_for(build_client(tmp_path, provider), evidence_store).run(
        request(metadata={"business_id": "business-a", "schedule_occurrence": "fresh"}),
        tenancy_scope=MarketIntelligenceTenancyScope(tenant_id="market-test-a", business_id="business-a"))
    tenant = "market-test-a"
    business = "business-a"
    owner = "owner-a"
    OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
        tenant_id=tenant, business_id=business, organization_id=business, name="Fixture", idempotency_key="org")
    now = int(datetime.now(UTC).timestamp() * 1000)
    def fact(kind, at, **payload):
        store.append_event({"tenant_id": tenant, "user_id": owner, "event_type": kind, "timestamp_ms": at,
                            "payload": {"business_id": business, **payload}})
    fact("admin_role_set", now-10000, target_user_id=owner, role="owner", enabled=True)
    for i in range(40):
        lead = f"lead-{i}"
        fact("sales_pipeline@v1", now-9000+i*10, step="lead_inbound", lead_id=lead)
        if i < 12:
            fact("sales_pipeline@v1", now-8000+i*10, step="lead_event", lead_id=lead, stage="qualified")
            fact("sales_pipeline@v1", now-7000+i*10, step="lead_event", lead_id=lead, stage="lost")
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture")
    policy = ApiKeyPolicy(store=keys)
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
                                security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    headers = {"X-API-Key": policy.issue_owner_session(tenant_id=tenant,business_id=business,subject=owner)[1]}
    return evidence_store, auth, headers, first["derived_evidence"]["evidence_id"], fact, provider


def app_for(store, evidence_store, auth):
    app, router = FastAPI(), APIRouter()
    register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, event_store=store, evidence_store=evidence_store)
    app.include_router(router)
    return app


def test_signed_preview_durable_executor_receipt_and_replay(tmp_path, monkeypatch):
    path = str(tmp_path / "events.sqlite")
    with SqliteEventStore(path) as store:
        evidence_store, auth, headers, evidence_id, fact, provider = setup(tmp_path, monkeypatch, store)
        with TestClient(app_for(store, evidence_store, auth), base_url="https://testserver") as client:
            url = "/business-workspace/acquisition/market-observations"
            response = client.get(url, headers=headers)
            assert response.status_code == 200
            opportunity = response.json()["opportunity"]
            hints = opportunity["action_hints"]
            assert hints["loss_stage"] == "qualified" and hints["loss_count"] == 12 and hints["lead_count"] == 40
            assert hints["buyer_demand_verified"] is False and hints["budget_minor"] == 0
            assert opportunity["saved_hypothesis_ids"] == []
            body = {"tenant_id": "market-test-a", "business_id": "business-a", "user_id": "owner-a",
                    "channel": "web", "actor_id": "owner-a", "meta": {"actor_id": "owner-a", "role_ids": ["owner"], "authenticated_command": {"source": "authenticated_api", "subject": "owner-a", "business_id": "business-a"}}, "goal": {"market_evidence_id": evidence_id, "constraints": [hints["review_key"]]}}
            env = SimpleNamespace(decision=SimpleNamespace(decision_id="sealed-1", correlation_id="corr-1"))
            with pytest.raises(PermissionError):
                handle_growth_strategy_generate({**body, "goal": {**body["goal"], "constraints": ["fake"]}},
                                                NoExternal(), env, event_store=store, llm=NoExternal())
            with pytest.raises(ValueError):
                handle_growth_strategy_generate({**body, "goal": {**body["goal"], "constraints": ["market:fake"]}},
                                                NoExternal(), env, event_store=store, llm=NoExternal())
            assert not GrowthStrategyService(event_store=store).backlog(tenant_id=body["tenant_id"], business_id=body["business_id"])
            first = handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
            assert first["router_evidence"]["verified"] and first["completion_event_id"]
            assert first["plan"].top_hypotheses[0].action_hints == hints | {"window_end_ms": first["plan"].top_hypotheses[0].action_hints["window_end_ms"]}
            assert first["plan"].notes[0] == "market_funnel_evidence_only"
            assert len(provider.calls) == 1
            readback = client.get(url, headers=headers).json()["opportunity"]
            assert readback["saved_hypothesis_ids"] == [first["plan"].top_hypotheses[0].hypothesis_id]
            now = int(datetime.now(UTC).timestamp() * 1000)
            fact("admin_role_set", now, target_user_id="owner-a", role="owner", enabled=False)
            assert client.get(url, headers=headers).json()["opportunity"] is None
            with pytest.raises(PermissionError):
                handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
            fact("admin_role_set", now+1, target_user_id="owner-a", role="owner", enabled=True)
    with SqliteEventStore(path) as store:
        replay = handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
        assert replay["completion_event_id"] == first["completion_event_id"]
        assert len(GrowthStrategyService(event_store=store).backlog(tenant_id=body["tenant_id"], business_id=body["business_id"])) == 1
        with pytest.raises(PermissionError):
            handle_growth_strategy_generate({**body, "business_id": "foreign"}, NoExternal(), env, event_store=store, llm=NoExternal())


def test_insufficient_and_stale_market_evidence_block(tmp_path, monkeypatch):

    from core.growth.strategy.service import market_funnel_hypothesis
    with SqliteEventStore(str(tmp_path / "events.sqlite")) as store:
        evidence, _, _, evidence_id, fact, _ = setup(tmp_path, monkeypatch, store)
        row = evidence.get(tenant_id="market-test-a", evidence_id=evidence_id)
        scope = {"tenant_id": "market-test-a", "business_id": "business-a"}
        payload = row.payload["payload"]
        stale = {**payload, "summary": {**payload["summary"], "observed_at": (datetime.now(UTC)-timedelta(days=31)).isoformat()}}
        assert market_funnel_hypothesis(store, replace(row, payload={**row.payload,"payload":stale}), **scope) is None
        assert market_funnel_hypothesis(store, row, **{**scope, "business_id":"foreign"}) is None
        with SqliteEventStore(str(tmp_path / "empty.sqlite")) as empty:
            assert market_funnel_hypothesis(empty, row, **scope) is None


def signed_executor_app(tmp_path, store, evidence_store, auth, ledger, snapshots, archive):
    """Actual HTTP perimeter/command signing + RuntimeGuard/RuntimeExecutor + ledger.
    Only the boot composition and output adapter are isolated test wiring.
    """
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
    from runtime.execution.executor_state import RuntimeExecutorInfra
    from runtime.executor import RuntimeExecutor
    from runtime.guard import RuntimeGuard
    from runtime.handlers import ActionHandlerRegistry
    from tenancy.tenant_policy_store import InMemoryTenantPolicyStore
    from tenancy.tenant_quota_guard import TenantQuotaGuard
    from tenancy.tenant_registry import InMemoryTenantRegistry
    keyring = Keyring({"fixture": {"secret": b"synthetic-market-proof-signing-key"}}, "fixture")
    def world(context, payload):
        return WorldStateV1(schema_version=1, user={"id": context.actor_id}, session={"source": "authenticated_api"},
                            product={}, economy={}, timestamp_ms=int(datetime.now(UTC).timestamp()*1000),
                            tenant_id=context.tenant_id, user_id=context.actor_id, meta={"business_id": payload.get("business_id", "")})

    binding = AuthenticatedDecisionCommandBinding(keyring=keyring, world_state_provider=world, snapshot_store=snapshots)
    events = EventLog(store, tenant="market-test-a")
    guard = RuntimeGuard(keyring, ledger, build_schema_registry(), event_log=events)
    handlers = ActionHandlerRegistry()
    handlers.register("growth_strategy_generate@v1", lambda payload, effects, env:
                      handle_growth_strategy_generate(payload, NoExternal(), env, event_store=store, llm=NoExternal()))
    executor = RuntimeExecutor(guard, handlers, events, policy_registry=PolicyRegistry(), snapshot_store=snapshots,
                               decision_archive=archive, operational_budget_service=resolve_operational_safety_runtime(default_root=tmp_path / "operational").service, runtime_infra=RuntimeExecutorInfra(event_store=store, snapshot_store=snapshots,
                                   decision_archive=archive, ledger=ledger, reliability_base_dir=str(tmp_path / "executor-reliability")))

    executor._governance_execution_guard = build_default_governance_execution_guard()

    class Service:
        def execute_action(self, action, **kwargs):
            result = executor.execute(action)
            proof = result.output.get("verification") or {}
            return {"status": "verified" if result.ok and proof.get("verified") else "blocked",
                    "action_type": action.decision.action, "reason": result.error, "details": {"decision_id": result.decision_id,
                      "verified": bool(proof.get("verified")), "external_refs": proof.get("external_refs", [])}}

        def startup_audit_events(self):
            return ()

    service = Service()
    service.event_store = store
    container = FastAPIDependencyContainer(boot_result=FastAPIBootResult(runtime=SimpleNamespace(metrics=InMemoryMetrics()),
        decision_application=service), tenant_registry=InMemoryTenantRegistry(), tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()), api_auth_bundle=auth,
        authenticated_decision_command_binding=binding)
    app = app_for(store, evidence_store, auth)
    app.include_router(create_api_router(application_service=service, dependency_container=container))
    return app


def test_actual_signed_http_runtime_executor_and_restricted_time_scale(tmp_path, monkeypatch):
    from governance.time_scale import TimeScale, assert_action_allowed
    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive
    from observability.platform.snapshot_store.sqlite_snapshot_store import SqliteSnapshotStore
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger
    monkeypatch.setenv("BUSINESAIOS_API_IDEMPOTENCY_PATH", str(tmp_path / "api-idem.sqlite3"))
    class DiskOwner:
        """Open an actual SQLite owner on the API worker thread per operation."""
        def __init__(self, factory, path):
            self.factory, self.path = factory, path

        def put(self, *args):
            with self.factory(str(self.path), tenant_id="market-test-a") as owner:
                return owner.put(*args)

        def get(self, *args):
            with self.factory(str(self.path), tenant_id="market-test-a") as owner:
                return owner.get(*args)

    snapshots = DiskOwner(SqliteSnapshotStore, tmp_path / "snapshots.sqlite")
    archive = DiskOwner(SqliteDecisionArchive, tmp_path / "archive.sqlite")
    with SqliteEventStore(str(tmp_path / "events.sqlite")) as store, SqliteLedger(str(tmp_path / "ledger.sqlite")) as ledger:
        evidence, auth, headers, eid, _, provider = setup(tmp_path, monkeypatch, store)
        with TestClient(signed_executor_app(tmp_path, store, evidence, auth, ledger, snapshots, archive), base_url="https://testserver") as client:
            url = "/business-workspace/acquisition/market-observations"
            hint = client.get(url, headers=headers).json()["opportunity"]["action_hints"]
            payload = {"tenant_id": "market-test-a", "business_id": "business-a", "user_id": "owner-a",
                       "channel": "web", "goal": {"market_evidence_id": eid, "constraints": [hint["review_key"]]}}
            request = {"action_type": "growth_strategy_generate@v1", "payload": payload}
            signed = {**headers, "X-Idempotency-Key": "market-proof", "X-Action-ID": "market-proof"}
            response = client.post("/actions/execute", headers=signed, json=request)
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "verified", response.text
            assert response.json()["details"]["verified"] is True and response.json()["details"]["external_refs"]
            again = client.post("/actions/execute", headers=signed, json=request)
            assert again.json() == response.json()
            assert len(client.get(url, headers=headers).json()["opportunity"]["saved_hypothesis_ids"]) == 1
            assert len(provider.calls) == 1
            assert client.post("/actions/execute", headers=signed, json={**request, "payload": {**payload,"business_id":"foreign"}}).status_code == 403
            with pytest.raises(RuntimeError):
                assert_action_allowed("growth_strategy_generate@v1", TimeScale.RUNTIME, payload={"channel":"web"})
            with pytest.raises(RuntimeError):
                assert_action_allowed("growth_strategy_generate@v1", TimeScale.EVOLUTION, payload={**payload,
                     "command_source":"authenticated_api","actor_id":"owner-a"})
