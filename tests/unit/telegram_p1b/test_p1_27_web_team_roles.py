"""P1-27: web staff cards over the existing event-sourced RBAC; changes only via the action pipeline."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.business_workspace_provider_routes as routes
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers


class Store:
    def __init__(self, events):
        self.events = events

    def iter_events(self, *, tenant_id, event_type=None, **_):
        return [e for e in self.events if e["tenant_id"] == tenant_id and e["event_type"] == event_type]


def _ev(kind, uid, item, enabled=True, tenant="t1"):
    field = "role" if kind == "admin_role_set" else "perm"
    return {"tenant_id": tenant, "event_type": kind, "payload": {"target_user_id": uid, field: item, "enabled": enabled}}


def test_staff_cards_follow_the_canonical_rbac():
    store = Store([_ev("admin_role_set", "42", "operator"), _ev("admin_role_set", "43", "marketer"),
                   _ev("admin_role_set", "43", "marketer", enabled=False), _ev("admin_perm_set", "44", "payments"),
                   _ev("admin_role_set", "99", "owner", tenant="other")])
    view = ProviderAdminRouteHandlers(customer_event_store=store).get_team(tenant_id="t1", actor_id="owner-1")
    cards = {row["user_id"]: row for row in view["staff"]}
    assert set(cards) == {"42", "43", "44"}  # other tenant never leaks
    assert cards["42"]["effective_role"] == "operator" and "customers" not in cards["42"]["permissions"]
    assert cards["43"]["roles"] == [] and cards["43"]["effective_role"] == "guest"  # revoked
    assert "payments" in cards["44"]["permissions"]
    assert view["change_actions"] == {"role": "admin_set_role@v1", "permission": "admin_set_perm@v1"}
    assert view["change_endpoint"] == "/actions/execute" and view["approval_required"] is True
    assert "marketing" not in view["grantable_roles"] and "admin" in view["grantable_roles"]


def test_route_is_flagged_and_owner_scoped(monkeypatch):
    seen = {}
    monkeypatch.setattr(routes, "_workspace_scope", lambda **_: (SimpleNamespace(actor_id="owner-1"), "t1", "b1"))
    handlers = SimpleNamespace(get_team=lambda **kw: seen.update(kw) or {"staff": []})
    router = APIRouter()
    routes.register_business_workspace_provider_routes(router=router, auth_bundle=None, provider_admin_handlers=handlers)
    app = FastAPI()
    app.include_router(router)
    http = TestClient(app)
    monkeypatch.delenv("BAI_WEB_TEAM_ROLES_ENABLED", raising=False)
    assert http.get("/business-workspace/team").status_code == 404
    monkeypatch.setenv("BAI_WEB_TEAM_ROLES_ENABLED", "1")
    assert http.get("/business-workspace/team").json() == {"staff": []}
    assert seen == {"tenant_id": "t1", "actor_id": "owner-1"}
