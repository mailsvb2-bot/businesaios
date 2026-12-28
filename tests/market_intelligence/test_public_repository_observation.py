from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from execution.market_intelligence_connector_resolver import MarketIntelligenceConnectorResolver
from execution.market_intelligence_effector_router import MarketIntelligenceProviderRoutedEffector
from execution.market_intelligence_loop import MarketIntelligenceLoop
from execution.market_intelligence_models import MarketIntelligenceIngestionRequest
from execution.market_intelligence_orchestration import MarketIntelligenceOrchestration, SyncSchedule
from execution.market_intelligence_schedule_store import PersistentMarketIntelligenceScheduleStore
from execution.market_intelligence_scheduler_service import MarketIntelligenceSchedulerService
from interfaces.market_intelligence.github_open_products import GithubOpenProductsConnector
from runtime._internal.market_intelligence.http_transport import HttpResponse
from runtime._internal.market_intelligence.provider_clients import MarketIntelligenceProviderClient
from runtime._internal.market_intelligence.provider_runtime import ProviderRuntimeError, ProviderRuntimeFactory
from runtime._internal.market_intelligence.state_store import SqliteMarketIntelligenceStateStore


def repository(identity=123, **changes):
    return {'id': identity, 'full_name': 'example/appointments', 'private': False,
            'visibility': 'public', 'html_url': 'https://github.com/example/appointments',
            'description': 'Public scheduling project', 'stargazers_count': 123,
            'forks_count': 10, 'open_issues_count': 2, 'updated_at': '2026-12-01T10:00:00Z',
            'owner': {'email': 'must-not-copy@example.invalid'}, **changes}


class ProviderFixture:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def execute(self, provider, request):
        self.calls.append((provider, request))
        return HttpResponse(200, {}, '', self.responses.pop(0), requested_at='2026-12-23T19:00:00Z')


def raw(*rows, **changes):
    return {'items': list(rows), 'total_count': 20, 'incomplete_results': False, **changes}


def build_client(tmp_path, transport):
    return MarketIntelligenceProviderClient(transport=transport,
        state_store=SqliteMarketIntelligenceStateStore(tmp_path / 'provider.sqlite'))


def request(**changes):
    return MarketIntelligenceIngestionRequest(
        tenant_id='market-test-a', provider='github_open_products', source_family='content_platform',
        action_type='sync_content_publications', query='appointment scheduling', limit=3, **changes)


def loop_for(client, evidence_store=None):
    resolver = MarketIntelligenceConnectorResolver(factories={
        'github_open_products': lambda: GithubOpenProductsConnector(provider_client=client)})
    def execute(action, payload):
        effector = MarketIntelligenceProviderRoutedEffector(action_type=action, connector_resolver=resolver)
        result = effector.execute({'payload': payload})
        return {**result.payload.get('connector_payload', {}), 'ok': result.verified, 'executed': result.executed,
                'code': result.code, 'message': result.message}
    return MarketIntelligenceLoop(execute_action=execute, evidence_store=evidence_store)


def test_one_actual_provider_contract_public_only_no_token_and_bounded_page(monkeypatch):
    monkeypatch.setenv('MI_GITHUB_OPEN_PRODUCTS_BASE_URL', 'https://private.example.invalid')
    monkeypatch.setenv('GITHUB_OPEN_PRODUCTS_TOKEN', 'never-send-this')
    factory = ProviderRuntimeFactory()
    plan = factory.build_plan(provider='github_open_products', operation='sync_publications',
                              payload={'query': 'appointment scheduling', 'limit': 500, 'max_pages': 10})
    assert plan.request.url == 'https://api.github.com/search/repositories'
    assert dict(plan.request.params) == {'q': 'appointment scheduling is:public', 'per_page': 100}
    assert 'Authorization' not in plan.request.headers
    assert plan.max_pages == 1
    assert plan.manifest['supported_operations'] == ['sync_publications', 'fetch_repos']
    with pytest.raises((KeyError, ProviderRuntimeError)):
        factory.build_plan(provider='github_open_products', operation='fetch_articles', payload={'query': 'appointments'})
    with pytest.raises(ProviderRuntimeError):
        factory.build_plan(provider='github_open_products', operation='sync_publications',
                           payload={'query': 'appointments', 'region': 'RU'})


def test_actual_routed_effector_to_world_state_and_replay(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    fixture = ProviderFixture(raw(repository()))
    first = loop_for(build_client(tmp_path, fixture)).run(request())
    assert len(fixture.calls) == 1
    assert first['provider'] == 'github_open_products'
    row = first['records'][0]
    assert row['title'] == 'example/appointments'
    assert row['evidence']['stars'] == 123 and row['evidence']['not_customer_count'] is True
    assert row['price'] is None and row['rating'] is None
    assert 'must-not-copy' not in str(first['records'])
    assert first['dataset_rows'][0]['features']['public_repository_activity']['stars'] == 123
    summary = first['world_state_patch']['summary']
    assert summary['matching_public_repositories'] == 20
    assert summary['sample_limited'] is True and summary['observation_replayed'] is False
    assert summary['evidence_kind'] == 'public_repository_activity'
    assert 'not buyers' in summary['interpretation']
    restarted_loop = loop_for(build_client(tmp_path, fixture))
    replay = restarted_loop.run(request())
    assert len(fixture.calls) == 1
    assert replay['records'] == first['records']
    assert replay['world_state_patch']['summary']['observation_replayed'] is True
    assert replay['world_state_patch']['summary']['observed_at'] == summary['observed_at']


@pytest.mark.parametrize('bad', [
    raw(repository(private=True)),
    raw(repository(stargazers_count=-1)),
    raw(repository(html_url='https://attacker.invalid/')),
    raw(repository(), incomplete_results=True),
    raw(repository(), total_count=0),
    raw('not-an-object'),
])
def test_malformed_provider_data_fails_closed(tmp_path, bad):
    fixture = ProviderFixture(bad)
    client = build_client(tmp_path, fixture)
    with pytest.raises(ProviderRuntimeError, match='invalid|incomplete'):
        client.execute_market_intelligence(provider='github_open_products', source_family='content_platform',
            operation='sync_publications', payload={'tenant_id':'test', 'query':'appointments', 'limit':3}, dry_run=False)
    assert len(fixture.calls) == 1


def test_empty_is_not_fabricated_and_dry_run_never_executes(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    fixture = ProviderFixture(raw(total_count=0))
    loop = loop_for(build_client(tmp_path, fixture))
    preview = loop.run(request(dry_run=True))
    assert preview['executed'] is False and not preview['records'] and not fixture.calls
    result = loop.run(request())
    assert result['records'] == [] and result['dataset_rows'] == []
    assert result['world_state_patch']['summary']['matching_public_repositories'] == 0


def test_real_schedule_runs_new_observation_at_next_cadence_and_scopes_tenants(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    fixture = ProviderFixture(raw(repository()), raw(repository(stargazers_count=124)), raw(repository(stargazers_count=125)))
    client = build_client(tmp_path, fixture)
    store = PersistentMarketIntelligenceScheduleStore(tmp_path / 'schedule.json')
    orchestration = MarketIntelligenceOrchestration(store=store)
    schedule = SyncSchedule(provider='github_open_products', source_family='content_platform', cadence_minutes=1,
                            cooldown_minutes=0, query='appointment scheduling', limit=3)
    orchestration.register('public-products', schedule)
    scheduler = MarketIntelligenceSchedulerService(loop=loop_for(client), orchestration=orchestration)
    first = scheduler.run_due(tenant_id='a')[0]
    assert first['records'][0]['evidence']['stars'] == 123
    assert scheduler.run_due(tenant_id='a') == ()
    restarted = MarketIntelligenceOrchestration(store=PersistentMarketIntelligenceScheduleStore(tmp_path / 'schedule.json'))
    restarted.register('public-products', schedule)
    scheduler = MarketIntelligenceSchedulerService(loop=loop_for(build_client(tmp_path, fixture)), orchestration=restarted)
    assert scheduler.run_due(tenant_id='a') == ()
    other = scheduler.run_due(tenant_id='b')[0]
    assert other['records'][0]['evidence']['stars'] == 124
    key = restarted._schedule_key('public-products', 'a')
    restarted.last_run_at[key] = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    second = scheduler.run_due(tenant_id='a')[0]
    assert second['records'][0]['evidence']['stars'] == 125
    assert first['idempotency_key'] != second['idempotency_key']
    assert len(fixture.calls) == 3


def test_public_source_observation_is_separate_per_authenticated_business(tmp_path, monkeypatch):
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
    from storage.evidence_store import SqliteEvidenceStore
    from storage.sqlite_fallback import SqliteSessionFactory
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    fixture = ProviderFixture(raw(repository(stargazers_count=123)), raw(repository(stargazers_count=124)))
    client = build_client(tmp_path, fixture)
    evidence = SqliteEvidenceStore(SqliteSessionFactory(tmp_path / 'evidence.sqlite'))
    first_scope = MarketIntelligenceTenancyScope(tenant_id='market-test-a', business_id='business-a')
    second_scope = MarketIntelligenceTenancyScope(tenant_id='market-test-a', business_id='business-b')
    one = loop_for(client, evidence).run(request(), tenancy_scope=first_scope)
    two = loop_for(client, evidence).run(request(), tenancy_scope=second_scope)
    replay = loop_for(client, evidence).run(request(), tenancy_scope=first_scope)
    assert len(fixture.calls) == 2
    assert one['business_id'] == replay['business_id'] == 'business-a'
    assert two['business_id'] == 'business-b'
    assert one['records'][0]['evidence']['stars'] == replay['records'][0]['evidence']['stars'] == 123
    assert two['records'][0]['evidence']['stars'] == 124
    assert one['idempotency_key'] != two['idempotency_key']
    assert one['derived_evidence']['evidence_id'] != two['derived_evidence']['evidence_id']
    assert one['derived_evidence'] == replay['derived_evidence']
    assert replay['world_state_patch']['summary']['observation_replayed'] is True
    assert all('business-' not in str(call[1].params) for call in fixture.calls)


def test_claimed_business_cannot_replace_trusted_scope_or_opt_in_from_unbound_request(tmp_path, monkeypatch):
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    fixture = ProviderFixture(raw(repository()))
    loop = loop_for(build_client(tmp_path, fixture))
    claimed = request(metadata={'business_id': 'business-b'})
    with pytest.raises(ValueError, match='verified business scope'):
        loop.run(claimed)
    with pytest.raises(ValueError, match='business scope mismatch'):
        loop.run(claimed, tenancy_scope=MarketIntelligenceTenancyScope(tenant_id='market-test-a', business_id='business-a'))
    assert not fixture.calls


def test_business_owner_reads_two_cadences_and_zero_without_false_demand(tmp_path, monkeypatch):
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_acquisition_routes import (
        register_business_workspace_acquisition_routes,
    )
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
    from storage.evidence_store import SqliteEvidenceStore
    from storage.sqlite_fallback import SqliteSessionFactory

    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    evidence_store = SqliteEvidenceStore(SqliteSessionFactory(tmp_path / 'evidence.sqlite'))
    fixture = ProviderFixture(raw(repository()), raw(total_count=0), raw(repository(identity=456)))
    loop = loop_for(build_client(tmp_path, fixture), evidence_store)
    scope_a = MarketIntelligenceTenancyScope(tenant_id='market-test-a', business_id='business-a')
    scope_b = MarketIntelligenceTenancyScope(tenant_id='market-test-a', business_id='business-b')
    first = loop.run(request(metadata={'business_id': 'business-a', 'schedule_occurrence': 'first'}), tenancy_scope=scope_a)
    assert first['derived_evidence']['derived_kind'] == 'public_repository_observation'
    restarted = loop_for(build_client(tmp_path, fixture), SqliteEvidenceStore(SqliteSessionFactory(tmp_path / 'evidence.sqlite')))
    replay = restarted.run(request(metadata={'business_id': 'business-a', 'schedule_occurrence': 'first'}), tenancy_scope=scope_a)
    assert replay['derived_evidence'] == first['derived_evidence']
    empty = restarted.run(request(metadata={'business_id': 'business-a', 'schedule_occurrence': 'second'}), tenancy_scope=scope_a)
    assert empty['derived_evidence']['evidence_id'] != first['derived_evidence']['evidence_id']
    assert empty['derived_evidence']['payload']['repositories'] == []
    other = restarted.run(request(metadata={'business_id': 'business-b', 'schedule_occurrence': 'first'}), tenancy_scope=scope_b)
    assert len(fixture.calls) == 3 and other['derived_evidence']['evidence_id'] != first['derived_evidence']['evidence_id']
    keys = PersistentApiKeyStore(path=tmp_path / 'keys.json', pepper='synthetic-local-market-test')
    policy = ApiKeyPolicy(store=keys)
    _, owner = policy.issue_owner_session(tenant_id='market-test-a', business_id='business-a', subject='owner-a')
    _, other_owner = policy.issue_owner_session(tenant_id='market-test-a', business_id='business-b', subject='owner-b')
    _, alien = policy.issue_owner_session(tenant_id='market-test-b', business_id='business-a', subject='alien')
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy), security_guard=ApiSecurityOwnerBundle.default(
        audit_path=tmp_path / 'audit.jsonl').api_surface_guard)
    router = APIRouter()
    register_business_workspace_acquisition_routes(router=router, auth_bundle=auth, evidence_store=evidence_store)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, base_url='https://testserver') as client:
        endpoint = '/business-workspace/acquisition/market-observations'
        def view(key):
            response = client.get(endpoint, headers={'X-API-Key': key})
            assert response.status_code == 200, response.text
            return response.json()
        output = view(owner)
        assert output['buyer_demand_verified'] is False and output['write_actions_enabled'] is False
        assert {row['evidence_id'] for row in output['observations']} == {first['derived_evidence']['evidence_id'], empty['derived_evidence']['evidence_id']}
        assert {row['summary']['matching_public_repositories'] for row in output['observations']} == {0, 20}
        assert 'must-not-copy' not in str(output)
        assert view(other_owner)['observations'][0]['evidence_id'] == other['derived_evidence']['evidence_id']
        assert view(alien)['observations'] == []
        assert client.get(endpoint).status_code in (401, 403)



def test_identical_source_receipts_keep_distinct_observation_occurrences(tmp_path, monkeypatch):
    from execution.market_intelligence_tenancy_scope import MarketIntelligenceTenancyScope
    from storage.evidence_wiring import build_canonical_evidence_store

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    provider = ProviderFixture(raw(repository()), raw(repository()))
    scope = MarketIntelligenceTenancyScope(tenant_id="market-test-a", business_id="business-a")
    def run(occurrence):
        return loop_for(build_client(tmp_path, provider), build_canonical_evidence_store()).run(
            request(metadata={"schedule_occurrence":occurrence}), tenancy_scope=scope)
    first, second = run("snapshot-one"), run("snapshot-two")
    assert first["records"] == second["records"] and len(provider.calls) == 2
    assert first["idempotency_key"] != second["idempotency_key"]
    for row in (first, second):
        assert row["derived_evidence"]["payload"]["observation_id"] == row["idempotency_key"]
    assert first["derived_evidence"]["evidence_id"] != second["derived_evidence"]["evidence_id"]
    assert run("snapshot-one")["derived_evidence"] == first["derived_evidence"]
    assert run("snapshot-two")["derived_evidence"] == second["derived_evidence"]
    assert len(provider.calls) == 2
