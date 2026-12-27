"""TED v3 documented contract, independent market-source evidence, and scheduler replay."""
from datetime import UTC, datetime, timedelta

import pytest

from execution.market_intelligence_connector_resolver import MarketIntelligenceConnectorResolver
from execution.market_intelligence_effector_router import MarketIntelligenceProviderRoutedEffector
from execution.market_intelligence_loop import MarketIntelligenceLoop
from execution.market_intelligence_models import MarketIntelligenceIngestionRequest
from execution.market_intelligence_orchestration import MarketIntelligenceOrchestration, SyncSchedule
from execution.market_intelligence_schedule_store import PersistentMarketIntelligenceScheduleStore
from execution.market_intelligence_scheduler_service import MarketIntelligenceSchedulerService
from interfaces.market_intelligence.content_platform_family import TedPublicProcurementConnector
from runtime._internal.market_intelligence.http_transport import HttpResponse
from runtime._internal.market_intelligence.provider_clients import MarketIntelligenceProviderClient
from runtime._internal.market_intelligence.provider_runtime import ProviderRuntimeError, ProviderRuntimeFactory
from runtime._internal.market_intelligence.state_store import SqliteMarketIntelligenceStateStore

PROVIDER = "ted_public_procurement"
QUERY = "CPV 30000000"

def notice(**overrides):
    return {"publication-number": "30945-2017", "publication-date": "2017-01-26+01:00",
            "notice-type": "qu-sy", "buyer-name": "must-not-retain", **overrides}

def raw(*rows, **overrides):
    return {"notices": list(rows), "totalNoticeCount": len(rows), "timedOut": False,
            "iterationNextToken": None, **overrides}

class Fixture:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
    def execute(self, provider, request):
        self.calls.append((provider, request))
        return HttpResponse(200, {}, "", self.responses.pop(0), requested_at="2026-12-27T11:00:00Z")

def build_client(tmp_path, transport):
    return MarketIntelligenceProviderClient(transport=transport, state_store=SqliteMarketIntelligenceStateStore(tmp_path / "provider.sqlite"))

def loop_for(client, evidence_store=None):
    resolver = MarketIntelligenceConnectorResolver(factories={PROVIDER: lambda: TedPublicProcurementConnector(provider_client=client)})
    def execute(action, payload):
        receipt = MarketIntelligenceProviderRoutedEffector(action_type=action, connector_resolver=resolver).execute({"payload": payload})
        return {**receipt.payload.get("connector_payload", {}), "ok": receipt.verified, "executed": receipt.executed,
                "code": receipt.code, "message": receipt.message}
    return MarketIntelligenceLoop(execute_action=execute, evidence_store=evidence_store)

def test_fixed_request_anonymous_read_only_public_query(monkeypatch):
    monkeypatch.setenv("MI_TED_BASE_URL", "https://attacker.invalid")
    factory = ProviderRuntimeFactory()
    plan = factory.build_plan(provider=PROVIDER, operation="sync_publications", payload={"query": QUERY, "limit": 999, "max_pages": 999})
    assert plan.request.url == "https://api.ted.europa.eu/v3/notices/search"
    assert plan.request.method == "POST" and not plan.request.headers and not plan.request.params
    assert plan.max_pages == 1 and plan.request.body["limit"] == 10
    assert plan.request.body["scope"] == "ACTIVE"
    assert plan.request.body["fields"] == ["publication-number", "publication-date", "notice-type"]
    assert plan.request.body["query"].startswith("classification-cpv = 30000000 AND notice-type IN")
    for payload in ({"query": QUERY + " OR buyer-name = anybody"}, {"query": QUERY, "account_ref": "private"}, {"query": QUERY, "region": "RU"}):
        with pytest.raises(ProviderRuntimeError):
            factory.build_plan(provider=PROVIDER, operation="sync_publications", payload=payload)
    with pytest.raises((KeyError, ProviderRuntimeError)):
        factory.build_plan(provider=PROVIDER, operation="fetch_repos", payload={"query": QUERY})

@pytest.mark.parametrize("response", [
    raw(notice(), timedOut=True), raw(notice(), totalNoticeCount=0),
    raw(notice(), iterationNextToken="unexpected"), raw(notice(), notice()), raw(totalNoticeCount=1),
    raw(notice(**{"publication-number": "https://evil.invalid"})),
    raw(notice(**{"publication-date": "2026-99-99"})),
    raw(notice(**{"notice-type": "can-standard"})),
    raw("bad"),
])
def test_bad_public_data_never_produces_observation(tmp_path, response):
    fixture = Fixture(response)
    with pytest.raises(ProviderRuntimeError):
        build_client(tmp_path, fixture).execute_market_intelligence(provider=PROVIDER, source_family="content_platform",
            operation="sync_publications", payload={"tenant_id": "test", "query": QUERY, "limit": 3}, dry_run=False)
    assert len(fixture.calls) == 1

def test_actual_routed_scheduler_replay_new_cadence_scope_and_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    fixture = Fixture(raw(notice(), totalNoticeCount=11272), raw(), raw(notice(**{"publication-number": "30946-2017"})))
    store = PersistentMarketIntelligenceScheduleStore(tmp_path / "schedule.json")
    orchestration = MarketIntelligenceOrchestration(store=store)
    schedule = SyncSchedule(provider=PROVIDER, source_family="content_platform", cadence_minutes=1,
                            cooldown_minutes=0, query=QUERY, limit=3)
    orchestration.register("public-procurement", schedule)
    loop = loop_for(build_client(tmp_path, fixture))
    request = MarketIntelligenceIngestionRequest(tenant_id="a", provider=PROVIDER, source_family="content_platform",
                                                action_type="sync_content_publications", query=QUERY, limit=3, dry_run=True)
    assert loop.run(request)["executed"] is False and not fixture.calls
    scheduler = MarketIntelligenceSchedulerService(loop=loop, orchestration=orchestration)
    first = scheduler.run_due(tenant_id="a")[0]
    assert len(fixture.calls) == 1 and not fixture.calls[0][1].params
    row = first["records"][0]
    assert row["url"] == "https://ted.europa.eu/en/notice/30945-2017/html"
    assert row["evidence"]["publication_date"] == "2017-01-26+01:00"
    assert row["evidence"]["not_customer_count"] is True and row["price"] is None
    assert "must-not-retain" not in str(first)
    assert first["summary"]["matching_public_notices"] == 11272
    assert first["summary"]["sample_limited"] is True
    assert first["dataset_rows"][0]["features"]["public_procurement_notice"]["notice_type"] == "qu-sy"
    assert scheduler.run_due(tenant_id="a") == ()
    restarted = MarketIntelligenceOrchestration(store=PersistentMarketIntelligenceScheduleStore(tmp_path / "schedule.json"))
    restarted.register("public-procurement", schedule)
    fresh = MarketIntelligenceSchedulerService(loop=loop_for(build_client(tmp_path, fixture)), orchestration=restarted)
    assert fresh.run_due(tenant_id="a") == ()
    empty = fresh.run_due(tenant_id="b")[0]
    assert empty["records"] == [] and empty["summary"]["matching_public_notices"] == 0
    key = restarted._schedule_key("public-procurement", "a")
    restarted.last_run_at[key] = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    second = fresh.run_due(tenant_id="a")[0]
    assert second["records"][0]["external_id"] == "30946-2017"
    assert len(fixture.calls) == 3


def test_trusted_configured_business_cadence_persists_scoped_evidence(tmp_path, monkeypatch):
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
    from storage.evidence_store import SqliteEvidenceStore
    from storage.sqlite_fallback import SqliteSessionFactory

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    fixture = Fixture(raw(notice()), raw(notice(**{"publication-number": "30946-2017"})), raw())
    evidence = SqliteEvidenceStore(SqliteSessionFactory(tmp_path / "evidence.sqlite"))
    store = PersistentMarketIntelligenceScheduleStore(tmp_path / "scoped-schedule.json")
    scope = MarketIntelligenceTenancyScope(tenant_id="a", business_id="business-a", allowed_providers=(PROVIDER,), max_limit=10)
    other = MarketIntelligenceTenancyScope(tenant_id="a", business_id="business-b", allowed_providers=(PROVIDER,), max_limit=10)

    def scheduler_for(business, schedule_store=store):
        orchestration = MarketIntelligenceOrchestration(store=schedule_store)
        orchestration.register("same-configured-name", SyncSchedule(provider=PROVIDER, source_family="content_platform",
            cadence_minutes=1, cooldown_minutes=0, query=QUERY, limit=3, metadata={"tenant_id": "a", "business_id": business}))
        return MarketIntelligenceSchedulerService(loop=loop_for(build_client(tmp_path, fixture), evidence), orchestration=orchestration)

    scheduler = scheduler_for("business-a")
    assert scheduler.run_due(tenant_id="a")[0]["code"] == "schedule_scope_mismatch"
    assert scheduler.run_due(tenant_id="a", tenancy_scope=other)[0]["code"] == "schedule_scope_mismatch"
    with pytest.raises(ValueError, match="tenant scope mismatch"):
        scheduler.run_due(tenant_id="foreign", tenancy_scope=scope)
    assert not fixture.calls and not scheduler.orchestration.last_run_at
    first = scheduler.run_due(tenant_id="a", tenancy_scope=scope)[0]
    assert first["business_id"] == "business-a"
    first_evidence = first["derived_evidence"]["evidence_id"]
    assert first["derived_evidence"]["derived_kind"] == "public_procurement_observation"
    assert len(fixture.calls) == 1
    assert scheduler_for("business-a").run_due(tenant_id="a", tenancy_scope=scope) == ()
    # If process died after committing evidence but before recording cadence,
    # its initial occurrence is a durable replay, not an external re-read.
    lost_checkpoint = scheduler_for("business-a", PersistentMarketIntelligenceScheduleStore(tmp_path / "lost-schedule.json"))
    replay = lost_checkpoint.run_due(tenant_id="a", tenancy_scope=scope)[0]
    assert replay["derived_evidence"]["evidence_id"] == first_evidence and len(fixture.calls) == 1
    # Same configured name in a different trusted business has a distinct
    # cadence key, request occurrence and evidence; neither scope leaks.
    foreign = scheduler_for("business-b").run_due(tenant_id="a", tenancy_scope=other)[0]
    assert foreign["business_id"] == "business-b" and len(fixture.calls) == 2
    assert foreign["derived_evidence"]["evidence_id"] != first_evidence
    assert scheduler_for("business-a").run_due(tenant_id="a", tenancy_scope=scope) == ()
    again = scheduler_for("business-a")
    key = again.orchestration._schedule_key("same-configured-name", "a", "business-a")
    again.orchestration.last_run_at[key] = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    second = again.run_due(tenant_id="a", tenancy_scope=scope)[0]
    assert second["summary"]["matching_public_notices"] == 0 and not second["records"]
    assert second["derived_evidence"]["evidence_id"] != first_evidence and len(fixture.calls) == 3
    rows = evidence.list_for_tenant(tenant_id="a", business_id="business-a", source_type="market_intelligence_derived")
    assert {row.evidence_id for row in rows} == {first_evidence, second["derived_evidence"]["evidence_id"]}
    assert {row.evidence_id for row in evidence.list_for_tenant(tenant_id="a", business_id="business-b", source_type="market_intelligence_derived")} == {foreign["derived_evidence"]["evidence_id"]}
    assert all("business-" not in str(req.body) for _, req in fixture.calls)
