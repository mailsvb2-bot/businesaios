"""Stand finding: a business-bound owner key could submit another business's business_id to /actions/execute."""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.public_core_routes import register_public_core_routes
from entrypoints.api.action_models import ExecuteActionResponse
from entrypoints.api.request_context import RequestContext


def _client(principal_business: str):
    calls = []

    def enforce(*, route_path, request_context, body=None, http_request=None):
        meta = {"authenticated_principal": True, **({"authenticated_business_id": principal_business} if principal_business else {})}
        return RequestContext(tenant_id="t1", actor_id="owner", subject="owner").with_metadata(**meta)

    def execute_action(request, **_):
        calls.append(dict(request.payload))
        return ExecuteActionResponse(status="accepted", action_type=request.action_type)

    router = APIRouter()
    register_public_core_routes(router=router, health_handler=None, handlers=SimpleNamespace(execute_action=execute_action),
                                headless_handlers=None, governance_handlers=None, business_memory_handlers=None,
                                governance_advanced_handlers=None, enforce_public_security=enforce)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), calls


def _post(client, business_id=None):
    payload = {"tenant_id": "t1", "op": "list", **({"business_id": business_id} if business_id else {})}
    return client.post("/actions/execute", json={"action_type": "sales_pipeline@v1", "payload": payload})


def test_foreign_business_id_is_refused_before_any_execution():
    client, calls = _client("biz-a")
    denied = _post(client, "biz-b")
    assert denied.status_code == 403 and denied.json()["detail"] == "api_business_scope_violation"
    assert calls == []


def test_own_or_absent_business_id_and_unbound_principals_pass_through():
    client, calls = _client("biz-a")
    assert _post(client, "biz-a").status_code == 200
    assert _post(client).status_code == 200
    service, service_calls = _client("")
    assert _post(service, "biz-b").status_code == 200  # principals without a bound business keep tenant-level rules
    assert len(calls) == 2 and len(service_calls) == 1


def test_crm_followup_uses_owner_and_exact_business_before_action_execution(monkeypatch):
    from adapters.api.fastapi import router_support

    seen = []
    def owner_scope(*, request, auth_bundle, required_scope):
        from fastapi import HTTPException
        seen.append(required_scope)
        if request.headers.get("x-owner") != "yes":
            raise HTTPException(403, "owner_business_scope_required")
        return None, "t1", "biz-a"

    monkeypatch.setattr(router_support, "business_owner_scope", owner_scope)
    client, calls = _client("biz-a")
    payload = {"tenant_id": "t1", "business_id": "biz-a", "op": "crm_followup", "channel": "web"}
    def execute(body, *, owner):
        return client.post("/actions/execute", headers={"X-Owner": owner},
                           json={"action_type": "sales_pipeline@v1", "payload": body})
    assert execute(payload, owner="no").status_code == 403
    assert execute({**payload, "business_id": "biz-b"}, owner="yes").status_code == 403
    assert execute({**payload, "channel": "telegram"}, owner="yes").status_code == 403
    assert calls == []
    assert execute(payload, owner="yes").status_code == 200
    assert calls == [payload] and seen == ["provider_control_plane"] * 4


def test_business_bound_team_writes_cannot_become_global():
    client, calls = _client("biz-a")
    for action, scope, actor, status in (("admin_set_role@v1", "", "owner", 403), ("admin_set_role@v1", "biz-b", "owner", 403),
                                         ("admin_set_perm@v1", "biz-a", "owner", 403), ("admin_set_role@v1", "biz-a", "other", 403),
                                         ("admin_set_role@v1", "biz-a", "owner", 200)):
        response = client.post("/actions/execute", json={"action_type": action, "payload": {"tenant_id": "t1", "business_id": scope, "admin_id": actor}})
        assert response.status_code == status
    assert calls == [{"tenant_id": "t1", "business_id": "biz-a", "admin_id": "owner"}]


def test_experiment_route_without_durable_owner_store_refuses_before_execution(monkeypatch):
    from adapters.api.fastapi import router_support

    monkeypatch.setattr(router_support, "business_owner_scope", lambda **_: (None, "t1", "biz-a"))
    client, calls = _client("biz-a")
    response = client.post("/actions/execute", json={"action_type":"create_experiment@v1",
        "payload":{"tenant_id":"t1","business_id":"biz-a","draft_only":True}})
    assert response.status_code == 403
    assert response.json()["detail"] == "experiment_draft_owner_required"
    assert calls == []


def test_crm_take_cannot_use_unbound_generic_scope(monkeypatch):
    from adapters.api.fastapi import router_support

    monkeypatch.setattr(router_support, "business_owner_scope", lambda **_: (None, "t1", "biz-a"))
    client, calls = _client("biz-a")
    response = client.post("/actions/execute", json={"action_type": "sales_pipeline@v1", "payload": {
        "tenant_id": "t1", "business_id": "biz-a", "user_id": "owner", "channel": "web", "op": "crm_take", "arg": "{}"}})
    assert response.status_code == 403 and response.json()["detail"] == "crm_take_owner_required"
    assert calls == []
