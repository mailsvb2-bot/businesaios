from __future__ import annotations

import inspect
from dataclasses import dataclass

import pytest
from fastapi import APIRouter, HTTPException, Response, status

from adapters.api.fastapi import control_plane_routes
from governance.rbac_contract import RoleId


@dataclass
class FakePrincipal:
    subject: str = "subject"
    actor_id: str = "actor"
    tenant_id: str = "tenant-demo"
    roles: tuple[RoleId, ...] = (RoleId.SYSTEM,)


class FakeRequestContext:
    def normalized_request_id(self) -> str:
        return "request-1"


class FakeRequest:
    headers = {
        "X-Event-Id": "event-1",
        "X-Topic": "topic-1",
        "x-amz-request-id": "aws-1",
    }

    async def body(self) -> bytes:
        return b"{\"ok\": true}"


class FakeRoutePermissionGuard:
    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    def enforce(self, *_args: object, **_kwargs: object) -> None:
        return None


class FakeTenantGuard:
    def enforce(self, **kwargs: object) -> str:
        tenant_id = kwargs.get("tenant_id")
        if tenant_id:
            return str(tenant_id)
        body = kwargs.get("body")
        if isinstance(body, dict) and body.get("tenant_id"):
            return str(body["tenant_id"])
        principal = kwargs.get("principal")
        return str(getattr(principal, "tenant_id", "tenant-demo"))


class FakeRateLimitBundle:
    def require_quota(self, *_args: object, **_kwargs: object) -> None:
        return None


class FakeSecurityGuard:
    def __init__(self, *, deny: bool = False) -> None:
        self.deny = deny
        self.calls: list[dict[str, object]] = []

    def enforce(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(dict(kwargs))
        if self.deny:
            raise PermissionError("denied")
        return {"ok": True}


class FakeHandlerBundle:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple[str, dict[str, object]]] = []

    def __getattr__(self, attr: str):
        def _handler(**kwargs: object) -> dict[str, object]:
            self.calls.append((attr, dict(kwargs)))
            if self.name == "admin" and attr == "capture_platform_snapshot":
                return {"snapshot_name": f"{kwargs['tenant_id']}:latest", "captured_at_utc": "2026-12-09T10:00:00+00:00"}
            if self.name == "webhook" and attr == "receive":
                return {
                    "accepted": True,
                    "handler_bundle": self.name,
                    "handler": attr,
                    "kwargs": dict(kwargs),
                }
            return {
                "handler_bundle": self.name,
                "handler": attr,
                "kwargs": dict(kwargs),
            }

        return _handler


class FakeProviderWebhookHandler(FakeHandlerBundle):
    def __init__(self, result: dict[str, object]) -> None:
        super().__init__("provider_admin")
        self.result = dict(result)

    def ingest_provider_webhook(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("ingest_provider_webhook", dict(kwargs)))
        return dict(self.result)


async def _fake_json_body(_request: object) -> dict[str, object]:
    if getattr(_request, "directory_request", False):
        return {"query_kind":"business_name", "query":"Studio", "limit":2}
    return {
        "tenant_id": "tenant-demo",
        "subject_type": "change",
        "subject_id": "subject-1",
        "reason": "because",
        "required_role_groups": [],
        "min_distinct_approvers": 1,
        "prohibit_self_approval": True,
        "outcome": "approve",
        "rationale": "ok",
        "layout": {"widgets": []},
        "file_path": "application/module.py",
        "risk_type": "coverage",
        "business_id": "business-1",
        "provider_key": "provider-1",
        "secret_name": "token",
        "mode": "read",
        "secret_kind": "api_key",
        "operation": "sync",
        "event_key": "event-1",
        "body": "payload",
        "requested_by": "actor",
        "probe_mode": "dry_run",
        "activate_runtime": False,
        "secrets": {"token": "secret"},
    }


def _route_kwargs(endpoint: object) -> dict[str, object]:
    kwargs: dict[str, object] = {}
    for name, parameter in inspect.signature(endpoint).parameters.items():
        if name == "request":
            request = FakeRequest()
            request.directory_request = endpoint.__name__ == "control_plane_directory"
            kwargs[name] = request
        elif name == "response":
            kwargs[name] = Response()
        elif name == "tenant_id":
            kwargs[name] = "tenant-demo"
        elif name == "business_id":
            kwargs[name] = "business-1"
        elif name == "provider_key":
            kwargs[name] = "provider-1"
        elif name == "connector_id":
            kwargs[name] = "connector-1"
        elif name == "queue_name":
            kwargs[name] = "queue-main"
        elif name == "approval_id":
            kwargs[name] = "approval-1"
        elif name == "file_path":
            kwargs[name] = "application/module.py"
        elif name == "block":
            kwargs[name] = "runtime"
        elif name == "risk_type":
            kwargs[name] = "coverage"
        elif name == "trace_id":
            kwargs[name] = "trace-1"
        elif name == "limit":
            kwargs[name] = 2
        elif name == "window_seconds":
            kwargs[name] = 60
        elif parameter.default is inspect.Parameter.empty:
            kwargs[name] = f"{name}-value"
    return kwargs


def _build_router(monkeypatch: pytest.MonkeyPatch, *, deny_security: bool = False, provider_admin_handlers: object | None = None, approval_handlers: object | None = None, admin_handlers: object | None = None) -> tuple[APIRouter, FakeSecurityGuard]:
    monkeypatch.setattr(
        control_plane_routes,
        "authorize_request",
        lambda **_kwargs: (FakeRequestContext(), FakePrincipal()),
    )
    monkeypatch.setattr(
        control_plane_routes,
        "tenant_if_present",
        lambda **_kwargs: "tenant-demo",
    )
    monkeypatch.setattr(control_plane_routes, "json_body", _fake_json_body)
    monkeypatch.setattr(control_plane_routes, "RoutePermissionGuard", FakeRoutePermissionGuard)
    monkeypatch.setattr(control_plane_routes, "first_role", lambda _principal: "admin")
    monkeypatch.setattr(control_plane_routes, "register_analytics_ops_routes", lambda **_kwargs: None)
    monkeypatch.setattr(control_plane_routes, "register_analytics_signed_export_routes", lambda **_kwargs: None)

    router = APIRouter()
    security_guard = FakeSecurityGuard(deny=deny_security)
    handlers = {
        "audit_handlers": FakeHandlerBundle("audit"),
        "approval_handlers": approval_handlers or FakeHandlerBundle("approval"),
        "admin_handlers": admin_handlers or FakeHandlerBundle("admin"),
        "connector_admin_handlers": FakeHandlerBundle("connector_admin"),
        "provider_admin_handlers": provider_admin_handlers or FakeHandlerBundle("provider_admin"),
        "metrics_handlers": FakeHandlerBundle("metrics"),
        "webhook_handlers": FakeHandlerBundle("webhook"),
        "queue_ops_handlers": FakeHandlerBundle("queue_ops"),
    }

    control_plane_routes.register_control_plane_routes(
        router=router,
        auth_bundle=object(),
        authz_bundle=object(),
        tenant_guard=FakeTenantGuard(),
        rate_limit_bundle=FakeRateLimitBundle(),
        security_guard=security_guard,
        analytics_ops_handlers=None,
        analytics_signed_export_handlers=None,
        **handlers,
    )
    return router, security_guard


@pytest.mark.asyncio
async def test_control_plane_registered_routes_execute_with_fake_bundles(monkeypatch: pytest.MonkeyPatch) -> None:
    router, security_guard = _build_router(monkeypatch)
    monkeypatch.setenv("BAI_WEB_DECISION_INBOX_ENABLED", "1")  # P1-35 route is default-OFF (404)
    monkeypatch.setenv("BAI_WEB_RECOVERY_ENABLED", "1")  # P1-36 route is default-OFF (404)
    import runtime.boot.env as boot_env
    monkeypatch.setattr(boot_env, "resolve_telegram_bot_token", lambda: "")  # no inbox DB in this test

    routes = [route for route in router.routes if hasattr(route, "endpoint")]
    assert len(routes) >= 30

    executed = 0
    for route in routes:
        endpoint = route.endpoint
        kwargs = _route_kwargs(endpoint)
        result = endpoint(**kwargs)
        if inspect.isawaitable(result):
            result = await result

        if endpoint.__name__ == "control_plane_directory":
            assert kwargs["response"].headers["Cache-Control"] == "no-store"
            assert result["handler"] == "search_platform_directory"
            assert result["kwargs"]["query"] == "Studio" and result["kwargs"]["limit"] == 2
        assert isinstance(result, dict)
        executed += 1

    assert executed >= 30
    assert security_guard.calls


class FakeApprovalLookupHandler(FakeHandlerBundle):
    def __init__(self) -> None:
        super().__init__("approval")

    def list_open(self, *, tenant_id: str) -> dict[str, object]:
        return {"tenant_id": tenant_id, "records": []}

    def get(self, *, approval_id: str) -> dict[str, object] | None:
        if approval_id == "missing":
            return None
        tenant_id = "other-tenant" if approval_id == "cross-tenant" else "tenant-demo"
        return {"approval_id": approval_id, "tenant_id": tenant_id, "status": "rejected"}


@pytest.mark.asyncio
async def test_approval_open_targeted_lookup_is_tenant_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = FakeApprovalLookupHandler()
    router, _ = _build_router(monkeypatch, approval_handlers=handler)
    route = next(route for route in router.routes if getattr(route, "path", "") == "/control-plane/approvals/open")

    own = await route.endpoint(FakeRequest(), approval_id="approval-1")
    assert own["lookup"] == {"approval_id": "approval-1", "tenant_id": "tenant-demo", "status": "rejected"}

    cross_tenant = await route.endpoint(FakeRequest(), approval_id="cross-tenant")
    assert cross_tenant["lookup"] is None

    missing = await route.endpoint(FakeRequest(), approval_id="missing")
    assert missing["lookup"] is None


@pytest.mark.asyncio
async def test_approval_open_targeted_lookup_is_owner_business_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    class Handler(FakeApprovalLookupHandler):
        def list_open(self, *, tenant_id: str, resume_limit=None, record_scope=None) -> dict[str, object]:
            return {"tenant_id": tenant_id, "records": [], "resume_candidates": []}
        def get(self, *, approval_id: str) -> dict[str, object] | None:
            business_id = "business-2" if approval_id == "cross-business" else "business-1"
            return {"approval_id": approval_id, "tenant_id": "tenant-demo", "status": "rejected", "metadata": {"business_id": business_id}}
    router, _ = _build_router(monkeypatch, approval_handlers=Handler())
    principal = FakePrincipal()
    principal.metadata = {"business_id": "business-1"}
    monkeypatch.setattr(control_plane_routes, "authorize_request", lambda **_: (FakeRequestContext(), principal))
    route = next(route for route in router.routes if getattr(route, "path", "") == "/control-plane/approvals/open")
    assert (await route.endpoint(FakeRequest(), approval_id="own-business"))["lookup"]["approval_id"] == "own-business"
    assert (await route.endpoint(FakeRequest(), approval_id="cross-business"))["lookup"] is None


@pytest.mark.asyncio
async def test_control_plane_security_permission_error_maps_to_http_403(monkeypatch: pytest.MonkeyPatch) -> None:
    router, _security_guard = _build_router(monkeypatch, deny_security=True)
    route = next(route for route in router.routes if getattr(route, "path", "") == "/control-plane/audit/actions")

    with pytest.raises(HTTPException) as exc_info:
        result = route.endpoint(**_route_kwargs(route.endpoint))
        if inspect.isawaitable(result):
            await result

    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
    assert exc_info.value.detail == "denied"


@pytest.mark.asyncio
async def test_vk_native_public_webhook_returns_plain_text_ack(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = FakeProviderWebhookHandler({'status': 'accepted', 'accepted': True, 'response_body': 'ok'})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    response = await route.endpoint('tenant-demo', 'business-1', 'vk_messaging', FakeRequest())
    assert response.body == b'ok' and response.media_type == 'text/plain'


@pytest.mark.asyncio
async def test_native_webhook_signature_failure_maps_to_http_403(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = FakeProviderWebhookHandler({'status': 'invalid_signature', 'accepted': False, 'response_body': None})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', 'max_messaging', FakeRequest())
    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
@pytest.mark.parametrize('provider_key', ['line_messaging', 'viber_messaging'])
async def test_line_viber_native_signature_failure_maps_to_http_403(monkeypatch: pytest.MonkeyPatch, provider_key: str) -> None:
    handler = FakeProviderWebhookHandler({'status': 'invalid_signature', 'accepted': False, 'response_body': None})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', provider_key, FakeRequest())
    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
@pytest.mark.parametrize('provider_key', ['line_messaging', 'viber_messaging', 'whatsapp_cloud', 'instagram_messaging', 'messenger_messaging'])
async def test_signed_webhook_http_boundary_does_not_parse_before_native_signature_verdict(monkeypatch: pytest.MonkeyPatch, provider_key: str) -> None:
    handler = FakeProviderWebhookHandler({'status': 'invalid_signature', 'accepted': False, 'response_body': None})
    monkeypatch.setattr('adapters.api.fastapi.provider_webhook_routes.ProviderPayloadNormalizers.parse_webhook_json', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('raw-signed webhook parsed before signature verdict')))
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', provider_key, FakeRequest())
    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
    assert handler.calls[-1][1]['payload']['body'] == b'{\"ok\": true}'


@pytest.mark.asyncio
@pytest.mark.parametrize('provider_key', ['line_messaging', 'whatsapp_cloud', 'instagram_messaging', 'messenger_messaging'])
async def test_native_batch_is_retryable_until_every_event_is_processed(monkeypatch: pytest.MonkeyPatch, provider_key: str) -> None:
    handler = FakeProviderWebhookHandler({'status': 'accepted', 'accepted': True, 'transport_ack_safe': False, 'response_body': None, 'metadata': {'batch_results': ({'event_key': 'line-1'}, {'event_key': 'line-2'})}})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', provider_key, FakeRequest())
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_vk_confirmation_without_code_fails_retryably(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = FakeProviderWebhookHandler({'status': 'accepted', 'accepted': True, 'response_body': None})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', 'vk_messaging', FakeRequest())
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_unprocessed_messaging_webhook_fails_retryably(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = FakeProviderWebhookHandler({'status': 'accepted', 'accepted': True, 'transport_ack_safe': False, 'response_body': None, 'metadata': {'messaging_handoff': {'inbound_message': {'channel': 'max'}}}})
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    with pytest.raises(HTTPException) as exc_info:
        await route.endpoint('tenant-demo', 'business-1', 'max_messaging', FakeRequest())
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_processed_max_webhook_can_ack_with_plain_http_success(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {'status': 'accepted', 'accepted': True, 'transport_ack_safe': True, 'response_body': None, 'metadata': {'messaging_handoff': {'inbound_message': {'channel': 'max'}}}}
    handler = FakeProviderWebhookHandler(payload)
    router, _ = _build_router(monkeypatch, provider_admin_handlers=handler)
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/providers/webhook/{tenant_id}/{business_id}/{provider_key}' and 'POST' in getattr(route, 'methods', set()))
    assert await route.endpoint('tenant-demo', 'business-1', 'max_messaging', FakeRequest()) == payload


@pytest.mark.asyncio
async def test_business_scoped_resume_filters_before_limit_and_recovers_legacy_business(monkeypatch: pytest.MonkeyPatch) -> None:
    class ApprovalHandler(FakeApprovalLookupHandler):
        resume_limit = 'unset'
        def list_open(self, *, tenant_id: str, resume_limit=None, record_scope=None) -> dict[str, object]:
            self.resume_limit = resume_limit
            newer = [{'approval_id': f'other-{idx}', 'action_name': 'provider.slack_messaging.message_send', 'business_id': 'other-business', 'resume_ready': True} for idx in range(60)]
            completed = [{'approval_id': f'done-{idx}', 'action_name': 'provider.slack_messaging.message_send', 'business_id': 'business-1', 'subject_fingerprint': f'done-{idx}', 'resume_ready': True} for idx in range(50)]
            target = {'approval_id': 'legacy-target', 'action_name': 'provider.slack_messaging.message_send', 'business_id': None, 'subject_fingerprint': 'target-ambiguous', 'resume_ready': True}
            return {'tenant_id': tenant_id, 'records': [], 'resume_candidates': [*newer, *completed, target]}
    class ProviderHandler(FakeHandlerBundle):
        batch_calls = 0
        def resolve_approved_message_business_id(self, *, tenant_id: str, approval_id: str) -> str:
            assert tenant_id == 'tenant-demo'
            return 'business-1' if approval_id == 'legacy-target' else ''
        def approved_message_completion_dispositions(self, **kwargs) -> dict[str, str]:
            self.batch_calls += 1
            assert kwargs['business_id'] == 'business-1'
            return {str(row['approval_id']): 'ambiguous' if row.get('subject_fingerprint') == 'target-ambiguous' else 'delivered' for row in kwargs['candidates']}
    approvals, providers = ApprovalHandler(), ProviderHandler('provider_admin')
    router, _ = _build_router(monkeypatch, approval_handlers=approvals, provider_admin_handlers=providers)
    principal = FakePrincipal()
    principal.metadata = {'business_id': 'business-1'}
    monkeypatch.setattr(control_plane_routes, 'authorize_request', lambda **_: (FakeRequestContext(), principal))
    route = next(route for route in router.routes if getattr(route, 'path', '') == '/control-plane/approvals/open')
    result = await route.endpoint(FakeRequest(), business_id='attacker-selected-business')
    assert approvals.resume_limit is None
    assert len(result['resume_candidates']) == 50
    assert result['resume_candidates'][0]['approval_id'] == 'legacy-target'
    assert result['resume_candidates'][0]['business_id'] == 'business-1'
    assert result['resume_candidates'][0]['completion_disposition'] == 'ambiguous'
    assert providers.batch_calls == 1


@pytest.mark.asyncio
async def test_targeted_resume_candidate_survives_actionable_recovery_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    class ApprovalHandler(FakeApprovalLookupHandler):
        def list_open(self, *, tenant_id: str, resume_limit=None, record_scope=None) -> dict[str, object]:
            rows = [{"approval_id": f"new-{idx}", "action_name": "provider.slack_messaging.message_send", "business_id": "business-1", "subject_fingerprint": f"new-{idx}", "resume_ready": True} for idx in range(60)]
            rows.append({"approval_id": "target", "action_name": "provider.slack_messaging.message_send", "business_id": "business-1", "subject_fingerprint": "target", "resume_ready": True})
            return {"tenant_id": tenant_id, "records": [], "resume_candidates": rows}
        def get(self, *, approval_id: str) -> dict[str, object] | None:
            return {"approval_id": approval_id, "tenant_id": "tenant-demo", "status": "approved", "metadata": {"business_id": "business-1"}}
    class ProviderHandler(FakeHandlerBundle):
        def approved_message_completion_dispositions(self, **kwargs) -> dict[str, str]:
            return {str(row['approval_id']): "ambiguous" for row in kwargs['candidates']}
    router, _ = _build_router(monkeypatch, approval_handlers=ApprovalHandler(), provider_admin_handlers=ProviderHandler("provider_admin"))
    principal = FakePrincipal()
    principal.metadata = {"business_id": "business-1"}
    monkeypatch.setattr(control_plane_routes, "authorize_request", lambda **_: (FakeRequestContext(), principal))
    route = next(route for route in router.routes if getattr(route, "path", "") == "/control-plane/approvals/open")
    result = await route.endpoint(FakeRequest(), approval_id="target")
    assert len(result["resume_candidates"]) == 50
    assert result["resume_candidates"][0]["approval_id"] == "target"
    assert result["lookup"]["approval_id"] == "target"


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [{}, {"captured_at_utc": "2026-12-09T10:00:00+00:00", "snapshot_name": "other:latest"}])
async def test_platform_snapshot_refuses_unconfirmed_receipt(monkeypatch, receipt):
    class Handler:
        def capture_platform_snapshot(self, *, tenant_id):
            assert tenant_id == "tenant-demo"
            return receipt

    router, _ = _build_router(monkeypatch, admin_handlers=Handler())
    route = next(route for route in router.routes if route.path == "/control-plane/admin/platform-snapshot")
    with pytest.raises(HTTPException) as exc:
        await route.endpoint(FakeRequest())
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_business_owner_approval_list_and_decision_are_isolated(monkeypatch, tmp_path):
    from entrypoints.api.approval_route_handlers import ApprovalRouteHandlers
    from governance.approval_store import PersistentApprovalStore
    from governance.control_plane_audit_log import PersistentGovernanceAuditLog

    handlers = ApprovalRouteHandlers(approval_store=PersistentApprovalStore(tmp_path / 'approvals.json'),
                                     audit_log=PersistentGovernanceAuditLog(tmp_path / 'audit.jsonl'))
    def requested(business_id, subject):
        return handlers.submit(tenant_id='tenant-demo', subject_type='action_execution', subject_id=subject,
            requested_by='runtime', reason=subject, required_role_groups=((RoleId.OWNER,),),
            metadata={'approval_resume_context': {'business_id': business_id, 'payload': {'text': subject}}})['approval_id']
    own = requested('business-1', 'own private message')
    foreign = requested('business-2', 'other private message')
    unbound = requested('', 'unbound private message')
    conflict = handlers.submit(tenant_id='tenant-demo', subject_type='action_execution', subject_id='conflict',
        requested_by='runtime', reason='conflicting stored scope', required_role_groups=((RoleId.OWNER,),),
        metadata={'business_id':'business-1', 'approval_resume_context': {'business_id':'business-2'}})['approval_id']
    router, _ = _build_router(monkeypatch, approval_handlers=handlers)
    principal = FakePrincipal(roles=(RoleId.OWNER,))
    principal.metadata = {'business_id': 'business-1'}
    monkeypatch.setattr(control_plane_routes, 'authorize_request', lambda **_: (FakeRequestContext(), principal))
    monkeypatch.setattr(control_plane_routes, 'first_role', lambda _: RoleId.OWNER)
    monkeypatch.setenv('BAI_WEB_DECISION_INBOX_ENABLED', '1')
    endpoints = {r.path:r.endpoint for r in router.routes}
    result = await endpoints['/control-plane/approvals/open'](FakeRequest(), business_id='business-2', approval_id=foreign)
    assert [row['approval_id'] for row in result['records']] == [own]
    assert result['lookup'] is None and result['count'] == result['history_count'] == 1
    assert foreign not in str(result) and unbound not in str(result) and conflict not in str(result) and 'other private message' not in str(result)
    inbox = await endpoints['/control-plane/approvals/owner-inbox'](FakeRequest(), business_id='business-2')
    assert [card['approval_id'] for card in inbox['cards']] == [own]
    decide = endpoints['/control-plane/approvals/{approval_id}/decide']
    for wrong in (foreign, unbound, conflict, 'missing'):
        with pytest.raises(HTTPException) as exc:
            await decide(wrong, FakeRequest())
        assert exc.value.status_code == 404
    assert handlers.get(approval_id=foreign)['status'] == handlers.get(approval_id=unbound)['status'] == 'requested'
    assert (await decide(own, FakeRequest()))['status'] == 'approved'
    # Tenant-level governance can still read its own complete audit scope.
    del principal.metadata
    tenant = await endpoints['/control-plane/approvals/open'](FakeRequest())
    assert set(row['approval_id'] for row in tenant['records']) == {foreign, unbound, conflict}
