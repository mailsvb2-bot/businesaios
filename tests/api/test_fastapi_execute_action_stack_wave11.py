from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from entrypoints.api.api_key_policy import ApiKeyPolicy, InMemoryApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from governance.rbac_contract import RoleId
from interfaces.api.fastapi_dependencies import FastAPIDependencyContainer
from interfaces.api.fastapi_router_adapter import create_api_router
from observability.action_audit_log import ActionAuditLog
from observability.decision_audit_log import DecisionAuditLog
from observability.metrics import InMemoryMetrics
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tenancy.tenant_policy_store import InMemoryTenantPolicyStore
from tenancy.tenant_quota_guard import TenantQuotaGuard
from tenancy.tenant_registry import InMemoryTenantRegistry
from tests.api._authenticated_command_fixture import build_authenticated_command_binding


@dataclass(frozen=True)
class _RuntimeStub:
    metrics: InMemoryMetrics = field(default_factory=InMemoryMetrics)


@dataclass(frozen=True)
class _BootResultStub:
    runtime: object
    decision_application: object
    startup_report: tuple[str, ...] = ()


def _test_auth_bundle(tmp_path):
    security_bundle = ApiSecurityOwnerBundle.default(audit_path=str(tmp_path / 'api-auth-audit.jsonl'))
    store = InMemoryApiKeyStore()
    _, raw_key = store.issue(
        tenant_id='tenant-a',
        subject='svc-test',
        actor_id='operator-test',
        roles=(RoleId.SYSTEM,),
    )
    return (
        AuthDependencyBundle(
            auth_policy=CompositeAuthPolicy(api_key_policy=ApiKeyPolicy(store=store)),
            security_guard=security_bundle.api_surface_guard,
        ),
        raw_key,
    )


def _secure_headers(raw_key: str, *, idempotency_key: str, action_id: str) -> dict[str, str]:
    return {
        'x-api-key': raw_key,
        'x-tenant-id': 'tenant-a',
        'x-idempotency-key': idempotency_key,
        'x-action-id': action_id,
    }


class _Service:
    def __init__(self) -> None:
        self.calls = 0
        self.event_store = MemoryEventStore()

    def execute_action(self, action, **kwargs):
        self.calls += 1
        return {
            'status': 'ok',
            'action_type': action.decision.action,
            'reason': 'executed',
            'details': {'echo': dict(action.decision.payload), 'kwargs': kwargs},
        }

    def startup_audit_events(self):
        return ()


def test_fastapi_execute_action_uses_canonical_stack_with_generated_request_context_ids(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv('BUSINESAIOS_API_IDEMPOTENCY_PATH', str(tmp_path / 'api-idem.sqlite3'))
    service = _Service()
    runtime = _RuntimeStub()
    auth_bundle, raw_key = _test_auth_bundle(tmp_path)
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=runtime, decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),
        api_auth_bundle=auth_bundle,
        authenticated_decision_command_binding=build_authenticated_command_binding(),
    )
    app_router = create_api_router(application_service=service, dependency_container=container)

    client = TestClient(app_router, base_url='https://testserver')
    response = client.post(
        '/actions/execute',
        json={'action_type': 'launch', 'payload': {'x': 1}},
        headers=_secure_headers(raw_key, idempotency_key='idem-generated-1', action_id='action-generated-1'),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload['status'] == 'ok'
    assert payload['action_type'] == 'launch'
    assert payload['details']['echo']['x'] == 1
    assert service.calls == 1


def test_fastapi_execute_action_threads_header_identity_into_canonical_stack(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv('BUSINESAIOS_API_IDEMPOTENCY_PATH', str(tmp_path / 'api-idem.sqlite3'))
    service = _Service()
    runtime = _RuntimeStub()
    auth_bundle, raw_key = _test_auth_bundle(tmp_path)
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=runtime, decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),
        api_auth_bundle=auth_bundle,
        authenticated_decision_command_binding=build_authenticated_command_binding(),
    )
    app_router = create_api_router(application_service=service, dependency_container=container)

    client = TestClient(app_router, base_url='https://testserver')
    response = client.post(
        '/actions/execute',
        json={'action_type': 'launch', 'payload': {'x': 1}},
        headers={
            'x-api-key': raw_key,
            'x-tenant-id': 'tenant-a',
            'x-idempotency-key': 'idem-header-1',
            'x-action-id': 'action-header-1',
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload['status'] == 'ok'
    assert payload['action_type'] == 'launch'
    assert payload['details']['echo']['x'] == 1
    assert service.calls == 1

    replay = client.post(
        '/actions/execute',
        json={'action_type': 'launch', 'payload': {'x': 999}},
        headers={
            'x-api-key': raw_key,
            'x-tenant-id': 'tenant-a',
            'x-idempotency-key': 'idem-header-1',
            'x-action-id': 'action-header-1',
        },
    )
    assert replay.status_code == 200
    replay_payload = replay.json()
    assert replay_payload['details']['echo']['x'] == 1
    assert service.calls == 1


def test_fastapi_execute_action_replay_does_not_fail_when_quota_is_exhausted_after_first_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv('BUSINESAIOS_API_IDEMPOTENCY_PATH', str(tmp_path / 'api-idem.sqlite3'))
    service = _Service()
    runtime = _RuntimeStub()
    auth_bundle, raw_key = _test_auth_bundle(tmp_path)
    policy_store = InMemoryTenantPolicyStore()
    policy_store.save(__import__('tests.unit.interfaces.api.test_execute_action_stack_wave11', fromlist=['_tenant_policy_bundle'])._tenant_policy_bundle('tenant-a', {'actions_per_hour': 1}))
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=runtime, decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=policy_store,
        tenant_quota_guard=TenantQuotaGuard(policy_store=policy_store),
        api_auth_bundle=auth_bundle,
        authenticated_decision_command_binding=build_authenticated_command_binding(),
    )
    app_router = create_api_router(application_service=service, dependency_container=container)

    client = TestClient(app_router, base_url='https://testserver')
    headers = {
        'x-api-key': raw_key,
        'x-tenant-id': 'tenant-a',
        'x-idempotency-key': 'idem-http-replay-1',
        'x-action-id': 'action-http-replay-1',
    }
    first = client.post('/actions/execute', json={'action_type': 'launch', 'payload': {'x': 1}}, headers=headers)
    second = client.post('/actions/execute', json={'action_type': 'launch', 'payload': {'x': 999}}, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()['details']['echo']['x'] == 1
    assert service.calls == 1


@dataclass(frozen=True)
class _RuntimeInfraStub:
    action_audit_log: ActionAuditLog = field(default_factory=ActionAuditLog)
    decision_audit_log: DecisionAuditLog = field(default_factory=DecisionAuditLog)
    event_store: object = field(default_factory=MemoryEventStore)


@dataclass(frozen=True)
class _RuntimeWithInfraStub:
    metrics: InMemoryMetrics = field(default_factory=InMemoryMetrics)
    runtime_infra: object = field(default_factory=_RuntimeInfraStub)


def test_fastapi_control_plane_uses_shared_decision_audit_log(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv('BUSINESAIOS_DATA_DIR', str(tmp_path))
    service = _Service()
    runtime = _RuntimeWithInfraStub()
    runtime.runtime_infra.decision_audit_log.record_payload({'decision_id': 'dec-1', 'trace_id': 'trace-1', 'tenant_id': 'tenant-a'})
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=runtime, decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),
        authenticated_decision_command_binding=build_authenticated_command_binding(),
    )
    router = create_api_router(application_service=service, dependency_container=container)
    app = FastAPI()
    app.include_router(router)

    assert container.decision_audit_log() is runtime.runtime_infra.decision_audit_log
    assert runtime.runtime_infra.decision_audit_log.list_by_trace(trace_id='trace-1', limit=10)[0]['decision_id'] == 'dec-1'


def test_fastapi_control_plane_audit_reads_same_execute_action_audit_log(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv('BUSINESAIOS_API_IDEMPOTENCY_PATH', str(tmp_path / 'api-idem.sqlite3'))
    service = _Service()
    runtime = _RuntimeWithInfraStub()
    auth_bundle, raw_key = _test_auth_bundle(tmp_path)
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=runtime, decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),
        api_auth_bundle=auth_bundle,
        authenticated_decision_command_binding=build_authenticated_command_binding(),
    )
    router = create_api_router(application_service=service, dependency_container=container)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, base_url='https://testserver')

    action_response = client.post(
        '/actions/execute',
        json={'action_type': 'launch', 'payload': {'x': 1}},
        headers={'x-api-key': raw_key, 'x-tenant-id': 'tenant-a', 'x-action-id': 'action-audit-1', 'x-idempotency-key': 'idem-audit-1'},
    )
    assert action_response.status_code == 200

    _ = client.get('/control-plane/audit/actions?trace_id=idem-does-not-matter', headers={
        'x-api-key': 'development-control-plane-key',
        'x-tenant-id': 'tenant-a',
        'x-actor-id': 'operator-1',
    })
    assert runtime.runtime_infra.action_audit_log.records
    assert any(str(item.get('action_id')) == 'action-audit-1' for item in runtime.runtime_infra.action_audit_log.records)


def test_action_worker_does_not_block_health_and_keeps_single_execution_slot(tmp_path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    monkeypatch.setenv('BUSINESAIOS_API_IDEMPOTENCY_PATH', str(tmp_path / 'api-idem.sqlite3'))
    entered = Event()
    release = Event()

    class BlockingService(_Service):
        def execute_action(self, action, **kwargs):
            if action.decision.payload.get('x') == 1:
                entered.set()
                if not release.wait(10):
                    raise AssertionError('test did not release action')
            return super().execute_action(action, **kwargs)

    service = BlockingService()
    auth_bundle, raw_key = _test_auth_bundle(tmp_path)
    container = FastAPIDependencyContainer(
        boot_result=_BootResultStub(runtime=_RuntimeStub(), decision_application=service),
        tenant_registry=InMemoryTenantRegistry(),
        tenant_policy_store=InMemoryTenantPolicyStore(),
        tenant_quota_guard=TenantQuotaGuard(policy_store=InMemoryTenantPolicyStore()),
        api_auth_bundle=auth_bundle,
        authenticated_decision_command_binding=build_authenticated_command_binding(),
        worker_owned_action_dispatch=True,  # This synthetic memory-only effect owner explicitly supports worker dispatch.
    )
    app_router = create_api_router(application_service=service, dependency_container=container)
    with TestClient(app_router, base_url='https://testserver') as client, ThreadPoolExecutor(max_workers=4) as pool:
        def submit(x, key):
            return client.post(
                '/actions/execute',
                json={'action_type': 'launch', 'payload': {'x': x}},
                headers=_secure_headers(raw_key, idempotency_key=key, action_id=key),
            )

        first = pool.submit(submit, 1, 'action-responsiveness-first')
        try:
            assert entered.wait(5)
            duplicate = pool.submit(submit, 1, 'action-responsiveness-first')
            second = pool.submit(submit, 2, 'action-responsiveness-second')
            health = pool.submit(client.get, '/healthz')
            assert health.result(timeout=3).status_code == 200
            assert not first.done()
            assert not second.done()
            assert not duplicate.done()
            assert service.calls == 0
        finally:
            release.set()
        for result in (first, duplicate, second):
            assert result.result(timeout=5).status_code == 200
        assert service.calls == 2, 'replay must not execute a second canonical action'
