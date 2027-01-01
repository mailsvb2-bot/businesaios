"""Conservative market research hypothesis; real provider adapter fixture, SQLite and owner readback."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from test_public_repository_observation import ProviderFixture, build_client, loop_for, raw, repository

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from application.business_discovery.workspace import BusinessDiscoveryWorkspace
from application.opportunity import OpportunityRegistry
from application.organization.registry import OrganizationRegistry
from contracts.action_budget import market_growth_review_key
from core.growth.strategy.service import GrowthStrategyService
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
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


def seed_market_journey(tmp_path, store, tenant, business, owner, provider_kind="github"):
    evidence_store = build_canonical_evidence_store()
    if provider_kind == "ted":
        from test_public_ted_observation import Fixture, notice
        from test_public_ted_observation import build_client as ted_client
        from test_public_ted_observation import loop_for as ted_loop
        from test_public_ted_observation import raw as ted_raw

        class FreshTEDFixture(Fixture):
            def execute(self, provider, request):
                return replace(super().execute(provider, request), requested_at=datetime.now(UTC).isoformat())

        provider = FreshTEDFixture(ted_raw(notice()), ted_raw(notice(**{"publication-number": "30946-2017"})))
        def factory():
            return ted_loop(ted_client(tmp_path, provider), evidence_store)
        provider_name, queries = "ted_public_procurement", ("CPV 30000000", "CPV 31000000")
    else:
        provider = FreshProviderFixture(raw(repository()), raw(repository(identity=456, full_name="example/newer", html_url="https://github.com/example/newer")))
        def factory():
            return loop_for(build_client(tmp_path, provider), evidence_store)
        provider_name, queries = "github_open_products", ("appointment scheduling", "calendar booking")
    scope = dict(tenant_id=tenant, business_id=business)
    registry = OpportunityRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
    workspace = BusinessDiscoveryWorkspace(ingress=None, state_engine=SimpleNamespace(snapshot_store=object()),
        public_market_loop_factory=factory,
        public_market_idempotency_store=InMemoryIdempotencyStore(), opportunity_registry=registry)
    def observe(key, query):
        receipt = workspace.read_public_market(**scope, query=query, idempotency_key=key, provider=provider_name)
        candidate = workspace.qualify_public_market(**scope, actor_id=owner, query=query, observation_key=key,
            observation_id=receipt["observation_id"], source_url=receipt["records"][0]["url"], research_focus="customer_need", provider=provider_name)
        assert candidate["source"]["evidence_id"] == receipt["evidence_id"]
        approved = workspace.review_public_market_candidate(**scope, actor_id=owner, opportunity_id=candidate["opportunity"]["opportunity_id"],
            expected_revision=candidate["revision"], review_decision="prioritize")
        return receipt, approved
    first, selected = observe("fresh-first", queries[0])
    newer, other = observe("fresh-second", queries[1])
    assert first["evidence_id"] != newer["evidence_id"]
    selection = {"market_evidence_id": first["evidence_id"], "market_opportunity_id": selected["opportunity"]["opportunity_id"], "market_review_revision": selected["revision"]}
    from application.organization.registry import active_businesses
    if business not in active_businesses(store, tenant_id=tenant):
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
    return evidence_store, selection, fact, provider


def crowd_out_priority_evidence(evidence_store, selection):
    """Synthetic unrelated recent observations displace both approved receipts."""
    from uuid import uuid4

    selected = evidence_store.get(tenant_id="market-test-a", evidence_id=selection["market_evidence_id"])
    payload = selected.payload["payload"]
    now = datetime.now(UTC)
    for i in range(101):
        identity = str(uuid4())
        evidence_store.append(replace(selected, evidence_id=identity, created_at=now+timedelta(microseconds=i),
            payload={**selected.payload, "payload": {**payload, "observation_id": identity, "query": f"synthetic new topic {i}"}}))
    recent = evidence_store.list_for_tenant(tenant_id=selected.tenant_id, business_id=selected.business_id,
        source_type="market_intelligence_derived", limit=100)
    assert selected.evidence_id not in {record.evidence_id for record in recent}
    foreign_id = str(uuid4())
    evidence_store.append(replace(selected, evidence_id=foreign_id, business_id="foreign", created_at=now))
    return foreign_id


def setup(tmp_path, monkeypatch, store, provider_kind="github"):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    tenant, business, owner = "market-test-a", "business-a", "owner-a"
    evidence_store, selection, fact, provider = seed_market_journey(tmp_path, store, tenant, business, owner, provider_kind)
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture")
    policy = ApiKeyPolicy(store=keys)
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
                                security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    headers = {"X-API-Key": policy.issue_owner_session(tenant_id=tenant,business_id=business,subject=owner)[1]}
    return evidence_store, auth, headers, selection, fact, provider


def app_for(store, evidence_store, auth):
    app, router = FastAPI(), APIRouter()
    register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, event_store=store, evidence_store=evidence_store)
    app.include_router(router)
    return app


@pytest.mark.parametrize("provider_kind", ["github", "ted"])
def test_signed_preview_durable_executor_receipt_and_replay(tmp_path, monkeypatch, provider_kind):
    path = str(tmp_path / "events.sqlite")
    with SqliteEventStore(path) as store:
        evidence_store, auth, headers, selection, fact, provider = setup(tmp_path, monkeypatch, store, provider_kind)
        with TestClient(app_for(store, evidence_store, auth), base_url="https://testserver") as client:
            url = "/business-workspace/acquisition/market-observations"
            from core.growth.strategy import service as strategy
            original_funnel = strategy._sales_funnel
            reads = []
            def counted(*args, **kwargs):
                reads.append(kwargs)
                return original_funnel(*args, **kwargs)
            with monkeypatch.context() as one_snapshot:
                one_snapshot.setattr(strategy, "_sales_funnel", counted)
                response = client.get(url, headers=headers)
            assert response.status_code == 200
            opportunities = response.json()["opportunities"]
            assert len(opportunities) == 2
            assert len(reads) == 1
            assert reads[0]["tenant_id"] == "market-test-a" and reads[0]["business_id"] == "business-a"
            assert {item["action_hints"]["window_end_ms"] for item in opportunities} == {reads[0]["now_ms"]}

            opportunity = next(row for row in opportunities if row["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])
            assert opportunity["action_hints"]["market_source_url"] == ("https://ted.europa.eu/en/notice/30945-2017/html" if provider_kind == "ted" else "https://github.com/example/appointments")
            if provider_kind == "ted":
                assert "давнее" in opportunity["mechanism"] and "права участия" in opportunity["mechanism"]
            hints = opportunity["action_hints"]
            assert hints["loss_stage"] == "qualified" and hints["loss_count"] == 12 and hints["lead_count"] == 40
            assert hints["buyer_demand_verified"] is False and hints["budget_minor"] == 0
            assert opportunity["saved_hypothesis_ids"] == []
            body = {"tenant_id": "market-test-a", "business_id": "business-a", "user_id": "owner-a",
                    "channel": "web", "actor_id": "owner-a", "meta": {"actor_id": "owner-a", "role_ids": ["owner"], "authenticated_command": {"source": "authenticated_api", "subject": "owner-a", "business_id": "business-a"}}, "goal": {**selection, "constraints": [hints["review_key"]]}}
            body.update(action_id=market_growth_review_key(body["goal"]), idempotency_key=market_growth_review_key(body["goal"]))
            env = SimpleNamespace(decision=SimpleNamespace(decision_id="api-command:market-test-a:"+body["action_id"], correlation_id="corr-1"))
            with pytest.raises(PermissionError):
                handle_growth_strategy_generate({**body, "goal": {**body["goal"], "constraints": ["fake"]}},
                                                NoExternal(), env, event_store=store, llm=NoExternal())
            bad_goal = {**body["goal"], "constraints": ["market:fake"]}
            with pytest.raises(ValueError):
                handle_growth_strategy_generate({**body, "goal": bad_goal, "action_id":market_growth_review_key(bad_goal), "idempotency_key":market_growth_review_key(bad_goal)},
                                                NoExternal(), env, event_store=store, llm=NoExternal())
            assert not GrowthStrategyService(event_store=store).backlog(tenant_id=body["tenant_id"], business_id=body["business_id"])
            first = handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
            assert first["router_evidence"]["verified"] and first["completion_event_id"]
            assert first["plan"]["top_hypotheses"][0]["action_hints"] == hints | {"window_end_ms": first["plan"]["top_hypotheses"][0]["action_hints"]["window_end_ms"]}
            assert first["plan"]["notes"][0] == "market_funnel_evidence_only"
            assert len(provider.calls) == 2
            readback = next(row for row in client.get(url, headers=headers).json()["opportunities"] if row["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])
            assert readback["saved_hypothesis_ids"] == [first["plan"]["top_hypotheses"][0]["hypothesis_id"]]
            now = int(datetime.now(UTC).timestamp() * 1000)
            fact("admin_role_set", now, target_user_id="owner-a", role="owner", enabled=False)
            assert client.get(url, headers=headers).json()["opportunities"] == []
            with pytest.raises(PermissionError):
                handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
            fact("admin_role_set", now+1, target_user_id="owner-a", role="owner", enabled=True)
    with SqliteEventStore(path) as store:
        replay = handle_growth_strategy_generate(body, NoExternal(), env, event_store=store, llm=NoExternal())
        assert replay["completion_event_id"] == first["completion_event_id"]
        assert len(GrowthStrategyService(event_store=store).backlog(tenant_id=body["tenant_id"], business_id=body["business_id"])) == 1
        with pytest.raises(PermissionError):
            handle_growth_strategy_generate({**body, "business_id": "foreign"}, NoExternal(), env, event_store=store, llm=NoExternal())


@pytest.mark.parametrize("provider_kind", ["github", "ted"])
def test_insufficient_and_stale_market_evidence_block(tmp_path, monkeypatch, provider_kind):

    from core.growth.strategy.service import market_funnel_hypothesis
    with SqliteEventStore(str(tmp_path / "events.sqlite")) as store:
        evidence, _, _, selection, fact, _ = setup(tmp_path, monkeypatch, store, provider_kind)
        row = evidence.get(tenant_id="market-test-a", evidence_id=selection["market_evidence_id"])
        scope = {"tenant_id": "market-test-a", "business_id": "business-a", "selection": {k:v for k,v in selection.items() if k != "market_evidence_id"}}
        payload = row.payload["payload"]
        stale = {**payload, "summary": {**payload["summary"], "observed_at": (datetime.now(UTC)-timedelta(days=31)).isoformat()}}
        assert market_funnel_hypothesis(store, replace(row, payload={**row.payload,"payload":stale}), **scope) is None
        assert market_funnel_hypothesis(store, row, **{**scope, "business_id":"foreign"}) is None
        from core.growth.strategy import service as strategy
        with monkeypatch.context() as no_funnel:
            no_funnel.setattr(strategy, "_sales_funnel", lambda *args, **kwargs: pytest.fail("unverified selection read CRM"))
            assert list(strategy.market_funnel_hypotheses(store, (
                (replace(row, business_id="foreign"),scope["selection"]),
                (row, {**scope["selection"],"market_review_revision":"stale"}),
            ),tenant_id=scope["tenant_id"],business_id=scope["business_id"])) == [None,None]
        fresh = list(strategy.market_funnel_hypotheses(store, (
            (row,{**scope["selection"],"market_review_revision":"stale"}),
            (row,scope["selection"]),
            (replace(row,business_id="foreign"),scope["selection"]),
        ),tenant_id=scope["tenant_id"],business_id=scope["business_id"]))
        assert fresh[0] is None and fresh[1] is not None and fresh[2] is None

        if provider_kind == "ted":
            corrupted = {**payload, "notices": [{**payload["notices"][0], "evidence": {**payload["notices"][0]["evidence"], "publication_date": "2026-01-01"}}]}
            assert market_funnel_hypothesis(store, replace(row, payload={**row.payload,"payload":corrupted}), **scope) is None
            assert market_funnel_hypothesis(store, replace(row, source="github_open_products"), **scope) is None
        with SqliteEventStore(str(tmp_path / "empty.sqlite")) as empty:
            assert market_funnel_hypothesis(empty, row, **scope) is None



def test_legacy_and_archived_research_cannot_admit_growth(tmp_path, monkeypatch):
    from application.opportunity import OpportunityProjector
    from core.growth.strategy.service import market_funnel_hypothesis

    with SqliteEventStore(str(tmp_path/"events.sqlite")) as store:
        evidence, _, _, selection, _, _ = setup(tmp_path, monkeypatch, store)
        scope = {"tenant_id":"market-test-a","business_id":"business-a"}
        row = evidence.get(tenant_id=scope["tenant_id"], evidence_id=selection["market_evidence_id"])
        chosen = {key:value for key,value in selection.items() if key != "market_evidence_id"}
        candidate = OpportunityProjector(store).public_market_candidate(**scope, opportunity_id=chosen["market_opportunity_id"])
        assert market_funnel_hypothesis(store, row, **scope, selection=chosen)
        registry = OpportunityRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        legacy_source = {key:value for key,value in candidate["source"].items() if key != "evidence_id"}
        registry.create(**scope, opportunity_id="legacy-research", idempotency_key="legacy-research", source_kind="public_repository_activity",
            stage_key="research_candidate", event_metadata={"actor_id":"owner-a","provenance":legacy_source})
        legacy = OpportunityProjector(store).public_market_candidate(**scope, opportunity_id="legacy-research")
        reviewed = registry.review_public_market_candidate(**scope, opportunity_id="legacy-research", actor_id="owner-a",
            expected_revision=legacy["revision"], review_decision="prioritize")
        assert market_funnel_hypothesis(store,row,**scope,selection={"market_opportunity_id":"legacy-research","market_review_revision":reviewed["revision"]}) is None
        registry.review_public_market_candidate(**scope, opportunity_id=chosen["market_opportunity_id"], actor_id="owner-a",
            expected_revision=chosen["market_review_revision"], review_decision="archive")
        assert market_funnel_hypothesis(store,row,**scope,selection=chosen) is None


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
                    "action_type": action.decision.action, "reason": result.error, "details": {"decision_id": result.decision_id, "correlation_id": action.decision.correlation_id, "verification":proof,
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


@pytest.mark.parametrize("provider_kind", ["github", "ted"])
def test_actual_signed_http_runtime_executor_and_restricted_time_scale(tmp_path, monkeypatch, provider_kind):
    from governance.time_scale import TimeScale, assert_action_allowed
    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive
    from observability.platform.snapshot_store.sqlite_snapshot_store import SqliteSnapshotStore
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger
    monkeypatch.setenv("BUSINESAIOS_API_IDEMPOTENCY_PATH", str(tmp_path / "api-idem.sqlite3"))
    monkeypatch.setenv("BUSINESAIOS_DATA_DIR", str(tmp_path / "runtime-data"))
    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_BACKEND", "file")
    monkeypatch.delenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_B64", raising=False)
    monkeypatch.setenv("BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH", str(tmp_path / "master.key"))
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
        evidence, auth, headers, selection, _, provider = setup(tmp_path, monkeypatch, store, provider_kind)
        with TestClient(signed_executor_app(tmp_path, store, evidence, auth, ledger, snapshots, archive), base_url="https://testserver") as client:
            url = "/business-workspace/acquisition/market-observations"
            hint = next(row["action_hints"] for row in client.get(url, headers=headers).json()["opportunities"] if row["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])
            payload = {"tenant_id": "market-test-a", "business_id": "business-a", "user_id": "owner-a",
                       "channel": "web", "goal": {**selection, "constraints": [hint["review_key"]]}}
            request = {"action_type": "growth_strategy_generate@v1", "payload": payload}
            key = market_growth_review_key(payload["goal"])
            signed = {**headers, "X-Idempotency-Key": key, "X-Action-ID": key}
            response = client.post("/actions/execute", headers=signed, json=request)
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "verified", response.text
            assert response.json()["details"]["verified"] is True and response.json()["details"]["external_refs"]
            again = client.post("/actions/execute", headers=signed, json=request)
            assert again.json() == response.json()
            assert sum(len(row["saved_hypothesis_ids"]) for row in client.get(url, headers=headers).json()["opportunities"]) == 1
            assert len(provider.calls) == 2
            assert client.post("/actions/execute", headers=signed, json={**request, "payload": {**payload,"business_id":"foreign"}}).status_code == 403
            with pytest.raises(RuntimeError):
                assert_action_allowed("growth_strategy_generate@v1", TimeScale.RUNTIME, payload={"channel":"web"})
            with pytest.raises(RuntimeError):
                assert_action_allowed("growth_strategy_generate@v1", TimeScale.EVOLUTION, payload={**payload,
                     "command_source":"authenticated_api","actor_id":"owner-a"})


@pytest.mark.parametrize("provider_kind", ["github", "ted"])
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_full_boot_selected_market_worker(tmp_path, provider_kind, backend):
    import subprocess
    import sys
    from pathlib import Path

    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev", "STORAGE_BACKEND":"sqlite", "DATA_DIR":str(tmp_path),
           "BUSINESAIOS_DATA_DIR":str(tmp_path), "BUSINESAIOS_HOME":str(tmp_path/"home"), "RUNTIME_DIR":str(tmp_path/"runtime"),
           "TENANT_ID":"parent-tenant", "ENV":"dev", "RUN_MODE":"demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER":"fixture", "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"), "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "PYTHONPATH":str(Path(__file__).resolve().parents[2]), "BAIOS_TEST_MARKET_PROVIDER":provider_kind}
    if backend == "postgres":
        import os
        from urllib.parse import urlparse
        dsn = os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
        env.update(STORAGE_BACKEND="postgres", POSTGRES_DSN=dsn, BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FULL_SELECTED_MARKET_WORKER_VERIFIED" in result.stdout


def _full_boot():
    import os
    from pathlib import Path

    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from core.growth.strategy.event_types import GROWTH_STRATEGY_GENERATED

    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    with pytest.MonkeyPatch.context() as monkeypatch:
        evidence, _, headers, selection, fact, provider = setup(Path(os.environ["DATA_DIR"]), monkeypatch, store, os.environ.get("BAIOS_TEST_MARKET_PROVIDER", "github"))
        foreign_id = crowd_out_priority_evidence(evidence, selection)
        with TestClient(surface.http_app, base_url="https://testserver") as client:
            url = "/business-workspace/acquisition/market-observations"
            history = client.get(url, headers=headers).json()
            views = history["opportunities"]
            assert len(views) == 2, f"approved topics disappeared after thirty recent observations: {len(views)}"
            observations = {row["evidence_id"] for row in history["observations"]}
            assert len(observations) == 32 and foreign_id not in observations and history["history_limited"]
            assert {row["action_hints"]["market_evidence_id"] for row in views} <= observations
            # A bounded direct read is never allowed to add a foreign or stale receipt.
            owner_get = type(evidence).get
            def unavailable_target(self, *, tenant_id, evidence_id):
                value = owner_get(self, tenant_id=tenant_id, evidence_id=evidence_id)
                if value is not None and evidence_id == selection["market_evidence_id"]:
                    payload = value.payload["payload"]
                    if override == "stale":
                        return replace(value, payload={**value.payload, "payload": {**payload, "summary": {
                            **payload["summary"], "observed_at": (datetime.now(UTC)-timedelta(days=31)).isoformat()}}})
                    return replace(value, business_id="foreign")
                return value
            for override in ("stale", "foreign"):
                with monkeypatch.context() as invalid_evidence:
                    invalid_evidence.setattr(type(evidence), "get", unavailable_target)
                    denied = client.get(url, headers=headers).json()
                assert selection["market_evidence_id"] not in {row["evidence_id"] for row in denied["observations"]}
                assert len(denied["opportunities"]) == 1
            hint = next(row["action_hints"] for row in views if row["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])
            other_hint = next(row["action_hints"] for row in views if row["action_hints"]["market_opportunity_id"] != selection["market_opportunity_id"])
            payload = {"tenant_id":"market-test-a", "business_id":"business-a", "user_id":"owner-a", "channel":"web",
                       "goal":{**selection, "constraints":[hint["review_key"]]}}
            request = {"action_type":"growth_strategy_generate@v1", "payload":payload}
            key = market_growth_review_key(payload["goal"])
            def send(body, *, action_key=key, auth=headers):
                return client.post("/actions/execute", headers={**auth, "X-Idempotency-Key":action_key, "X-Action-ID":action_key}, json=body)
            for changed in ({"market_evidence_id":other_hint["market_evidence_id"]}, {"market_review_revision":"stale"},
                            {"market_opportunity_id":other_hint["market_opportunity_id"]}):
                invalid = send({**request,"payload":{**payload,"goal":{**payload["goal"],**changed}}})
                assert invalid.status_code == 409, invalid.text
            assert send(request, action_key="different-key").status_code == 403
            assert send({**request,"payload":{**payload,"n":1}}).status_code == 403
            assert not list(store.iter_events(tenant_id="market-test-a",event_type=GROWTH_STRATEGY_GENERATED))
            created = send(request)
            assert created.status_code == 200 and created.json()["status"] == "verified", created.text
            assert created.json()["details"]["verification"]["external_refs"]
            assert created.json()["details"]["effect_delivery"]["reconciliation"]["is_clean"]
            assert send(request).json() == created.json()
            assert len(list(store.iter_events(tenant_id="market-test-a", event_type=GROWTH_STRATEGY_GENERATED))) == 1
            saved = client.get(url, headers=headers).json()["opportunities"]
            assert [(r["action_hints"]["market_opportunity_id"], len(r["saved_hypothesis_ids"])) for r in saved] == [
                (r["action_hints"]["market_opportunity_id"], int(r["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])) for r in views]
            assert len(provider.calls) == 2
            now = int(datetime.now(UTC).timestamp()*1000)
            fact("admin_role_set",now,target_user_id="owner-b",role="owner",enabled=True)
            policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=Path(os.environ["DATA_DIR"])/"keys.json", pepper="fixture"))
            other_auth = {"X-API-Key":policy.issue_owner_session(tenant_id="market-test-a",business_id="business-a",subject="owner-b")[1]}
            other = send({**request,"payload":{**payload,"user_id":"owner-b"}}, auth=other_auth)
            assert other.status_code == 200 and other.json()["reason"] == "idempotency_authenticated_request_mismatch", other.text
            unrelated = send({"action_type":"pricing.publish_offer","payload":{}}, auth=headers)
            assert unrelated.status_code == 200 and unrelated.json()["reason"] == "idempotency_authenticated_request_mismatch", unrelated.text

            # A response may be lost after the canonical worker committed.
            # An updated denominator invalidates the original review identity,
            # even if the opportunity and review revision have not changed.
            fact("sales_pipeline@v1", now, step="lead_inbound", lead_id="fresh-crm-denominator")
            changed_views = client.get(url, headers=headers).json()["opportunities"]
            changed_hint = next(row["action_hints"] for row in changed_views
                if row["action_hints"]["market_opportunity_id"] == selection["market_opportunity_id"])
            assert changed_hint["market_review_revision"] == hint["market_review_revision"]
            assert changed_hint["lead_count"] == hint["lead_count"] + 1
            assert changed_hint["review_key"] != hint["review_key"]
            assert send(request).status_code == 409
            assert len(list(store.iter_events(tenant_id="market-test-a", event_type=GROWTH_STRATEGY_GENERATED))) == 1
            fact("admin_role_set",now+1,target_user_id="owner-a",role="owner",enabled=False)
            assert client.get(url,headers=headers).json()["opportunities"] == []
            blocked = send(request)
            assert blocked.status_code == 403, blocked.text
            assert len(list(store.iter_events(tenant_id="market-test-a",event_type=GROWTH_STRATEGY_GENERATED))) == 1
    print("FULL_SELECTED_MARKET_WORKER_VERIFIED")


if __name__ == "__main__":
    _full_boot()
