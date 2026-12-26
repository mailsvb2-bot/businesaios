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
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "0")
    assert http.get("/business-workspace/team").status_code == 404
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    assert http.get("/business-workspace/team").json() == {"staff": []}
    assert seen == {"tenant_id": "t1", "actor_id": "owner-1", "business_id": "b1"}


def test_account_consolidation_preview_uses_only_existing_scoped_iam(monkeypatch):
    from copy import deepcopy

    from core.admin.roles_read_model import account_consolidation_preview

    def scoped(uid, role, business, tenant="t1"):
        event = _ev("admin_role_set", uid, role, tenant=tenant)
        event["payload"]["business_id"] = business
        return event

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    store = Store([scoped("42", "operator", "b1"), scoped("43", "marketer", "b1"),
                   scoped("42", "admin", "b2"), scoped("99", "owner", "b2"),
                   scoped("98", "owner", "b1", "t2")])
    store.events.append(_ev("admin_perm_set", "42", "payments"))
    view = ProviderAdminRouteHandlers(customer_event_store=store).get_team(tenant_id="t1", actor_id="owner-1", business_id="b1")
    cards = {row["user_id"]: row for row in view["staff"]}
    assert set(cards) == {"42", "43"} and cards["42"]["roles"] == ["operator"]
    assert "payments" not in cards["42"]["permissions"] and "admin" not in view["grantable_roles"]
    assert "permission" not in view["change_actions"] and view["business_id"] == "b1"
    before = deepcopy(store.events)
    scope = dict(tenant_id="t1", business_id="b1", source_user_id="42", target_user_id="43")
    result = account_consolidation_preview(store, **scope)
    assert result["source_roles"] == ["operator"]
    assert result["target_roles"] == ["marketer"]
    assert result["proposed_role_expansion"] == ["operator"]
    assert result["can_apply"] is False
    assert "ownership_not_verified" in result["blockers"]
    assert "nonlocal_access_requires_platform_review" in result["blockers"]
    assert account_consolidation_preview(store, **scope) == result
    assert store.events == before
    for target in ("99", "98", "404"):
        import pytest
        with pytest.raises(KeyError, match="account_pair_not_found"):
            account_consolidation_preview(store, **{**scope, "target_user_id": target})
    for target in ("42", "043", "４３", "-43"):
        with pytest.raises(ValueError, match="invalid_account_pair"):
            account_consolidation_preview(store, **{**scope, "target_user_id": target})
    store.events.append(scoped("43", "operator", "b1"))
    changed = account_consolidation_preview(store, **scope)
    assert changed["proposed_role_expansion"] == []
    assert changed["preview_fingerprint"] != result["preview_fingerprint"]
    assert changed["can_apply"] is False
    monkeypatch.delenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", raising=False)
    with pytest.raises(ValueError, match="scoped_identity_authority_unavailable"):
        account_consolidation_preview(store, **scope)


def test_account_preview_endpoint_rechecks_business_and_refuses_mutation(monkeypatch, tmp_path):
    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle

    monkeypatch.setenv("BAI_WEB_TEAM_ROLES_ENABLED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    from application.organization.registry import OrganizationRegistry
    from core.events.log import EventLog
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    with SqliteEventStore(str(tmp_path/"preview.sqlite")) as store:
        registry = OrganizationRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore())
        for business in ("b1","b2"):
            registry.create(tenant_id="t1",business_id=business,organization_id=business,idempotency_key="org-"+business)
        log = EventLog(store,tenant="t1")
        for actor,role,business in (("42","operator","b1"),("43","operator","b1"),("owner-a","owner","b1"),("owner-b","owner","b2")):
            log.emit(event_type="admin_role_set",source="admin_state",user_id="operator",
                     payload={"target_user_id":actor,"role":role,"enabled":True,"business_id":business})
        policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test"))
        _, owner = policy.issue_owner_session(tenant_id="t1", business_id="b1", subject="owner-a")
        _, alien = policy.issue_owner_session(tenant_id="t1", business_id="b2", subject="owner-b")
        _, provisional = policy.issue_owner_session(tenant_id="t1", business_id="b1", subject="provisional")
        auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        routes.register_business_workspace_provider_routes(
            router=router, auth_bundle=auth, provider_admin_handlers=ProviderAdminRouteHandlers(customer_event_store=store))
        app = FastAPI()
        app.include_router(router)
        http = TestClient(app, base_url="https://testserver")
        path = "/business-workspace/team/account-consolidation?source_user_id=42&target_user_id=43"
        assert http.get(path).status_code == 401
        assert http.get(path, headers={"X-API-Key": alien}).status_code == 404
        assert http.get(path, headers={"X-API-Key": provisional}).status_code == 403
        assert [row["user_id"] for row in http.get("/business-workspace/team", headers={"X-API-Key": alien}).json()["staff"]] == ["owner-b"]
        assert len(http.get("/business-workspace/team", headers={"X-API-Key": owner}).json()["staff"]) == 3
        response = http.get(path + "&business_id=b2&tenant_id=t2", headers={"X-API-Key": owner})
        assert response.status_code == 200 and not response.json()["can_apply"]
        assert response.headers["cache-control"]=="no-store" and "dependent_record_migration_unverified" in response.json()["blockers"]
        assert http.post(path, headers={"X-API-Key": owner}).status_code == 405
        assert http.get(path.replace("43", "99"), headers={"X-API-Key": owner}).status_code == 404
        assert len(list(store.iter_events(tenant_id="t1",event_type="admin_role_set"))) == 4


def test_account_review_dual_authenticated_consent_survives_restart_without_merging(monkeypatch, tmp_path):
    import time

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from application.organization.registry import OrganizationRegistry
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW
    from core.events.log import EventLog
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from governance.rbac_contract import RoleId
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    monkeypatch.setenv("BAI_WEB_TEAM_ROLES_ENABLED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("PRODUCTION_STRICT_EVENTS", "1")
    key_path, event_path = tmp_path / "keys.json", str(tmp_path / "events.sqlite")
    store = PersistentApiKeyStore(path=key_path, pepper="test")
    policy = ApiKeyPolicy(store=store)

    def issue(actor, business="b1", *, tenant="t1", kind="user", subject=None):
        return store.issue(tenant_id=tenant, subject=subject or actor, actor_id=actor, roles=(RoleId.OPERATOR,), scopes=("account_consolidation_consent",),
                           metadata={"principal_kind": kind, "business_id": business})[1]

    _, owner = policy.issue_owner_session(tenant_id="t1", business_id="b1", subject="owner")
    _, claimant = policy.issue_owner_session(tenant_id="t1", business_id="b1", subject="claimant")
    source, target = issue("42"), issue("43")
    other, alien, cross = issue("44"), issue("42", "b2"), issue("42", tenant="t2")
    service, delegated = issue("42", kind="service"), issue("42", subject="other-account")
    endpoint = "/business-workspace/team/account-consolidation/review"

    def http_for(events):
        auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=ApiKeyPolicy(
            store=PersistentApiKeyStore(path=key_path, pepper="test"))),
            security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        routes.register_business_workspace_provider_routes(
            router=router, auth_bundle=auth, provider_admin_handlers=ProviderAdminRouteHandlers(customer_event_store=events))
        app = FastAPI()
        app.include_router(router)
        return TestClient(app, base_url="https://testserver")

    def grant(events, uid, on=True, role="operator", business="b1"):
        EventLog(events, tenant="t1").emit(event_type="admin_role_set", source="admin_state", user_id="owner",
            payload={"target_user_id": uid, "role": role, "enabled": on, "business_id": business})

    review_id = "0123456789abcdef" * 2
    with SqliteEventStore(event_path) as events:
        registry = OrganizationRegistry(event_store=events,idempotency_store=InMemoryIdempotencyStore())
        for tenant,business in (("t1","b1"),("t1","b2"),("t2","b1")):
            registry.create(tenant_id=tenant,business_id=business,organization_id=business,idempotency_key=f"{tenant}-{business}")
        for actor in ("42", "43", "44"):
            grant(events, actor)
        grant(events,"owner",role="owner")
        grant(events,"claimant",role="owner",business="b2")
        http = http_for(events)

        def post(key, action, **data):
            return http.post(endpoint, headers={"X-API-Key": key}, json={"action": action, "review_id": review_id, **data})

        preview = http.get("/business-workspace/team/account-consolidation?source_user_id=42&target_user_id=43",
                           headers={"X-API-Key": owner}).json()
        pair = {key: preview[key] for key in ("source_user_id", "target_user_id", "preview_fingerprint")}
        assert post(source, "request", **pair).status_code == 403
        assert post(claimant, "request", **pair).status_code == 403
        assert post(claimant, "status").status_code == 403
        assert post(owner, "request", **{**pair, "preview_fingerprint": "forged"}).status_code == 409
        request = post(owner, "request", **pair).json()
        assert request["review_valid"] and request["confirmed_account_ids"] == []
        assert post(owner, "request", **pair).json() == request
        assert post(owner, "participant_status").status_code == 403
        for key, label in ((other, "other"), (alien, "alien"), (cross, "cross")):
            response = post(key, "participant_status")
            assert response.status_code == 404, (label, response.json())
        for key in (service, delegated):
            assert post(key, "participant_status").status_code == 403
        participant = post(source, "participant_status").json()
        assert not participant["self_confirmed"] and "target_roles" not in participant
        assert post(source, "confirm", preview_fingerprint="wrong").status_code == 409
        assert post(source, "confirm", preview_fingerprint=participant["preview_fingerprint"],
                    actor_id="43", tenant_id="t2", business_id="b2").json()["self_confirmed"]
        assert post(source, "confirm", preview_fingerprint=participant["preview_fingerprint"]).json()["self_confirmed"]
        status = post(owner, "status").json()
        assert status["confirmed_account_ids"] == ["42"] and not status["both_accounts_confirmed"]
        assert len(list(events.iter_events(tenant_id="t1", event_type=ACCOUNT_CONSOLIDATION_REVIEW))) == 2

    with SqliteEventStore(event_path) as events:
        http = http_for(events)
        assert post(target, "confirm", preview_fingerprint=pair["preview_fingerprint"]).json()["self_confirmed"]
        status = post(owner, "status").json()
        assert status["both_accounts_confirmed"] and status["confirmed_account_ids"] == ["42", "43"]
        assert status["can_apply"] is False
        assert len(list(events.iter_events(tenant_id="t1", event_type=ACCOUNT_CONSOLIDATION_REVIEW))) == 3
        assert len(list(events.iter_events(tenant_id="t1", event_type="admin_role_set"))) == 5
        # Revoked initiating owner cannot preview/inspect/replay or solicit consent.
        grant(events,"owner",False,role="owner")
        assert http.get("/business-workspace/team/account-consolidation?source_user_id=42&target_user_id=43",headers={"X-API-Key":owner}).status_code==403
        assert post(owner,"status").status_code==403
        assert post(owner,"request",**pair).status_code==403
        assert post(source,"confirm",preview_fingerprint=pair["preview_fingerprint"]).status_code==403
        grant(events,"owner",True,role="owner")
        assert not post(owner,"status").json()["review_valid"]
        assert post(owner,"request",**pair).status_code==409
        # A new review binds the restored authority; the old snapshot never revives.
        preview=http.get("/business-workspace/team/account-consolidation?source_user_id=42&target_user_id=43",headers={"X-API-Key":owner}).json()
        pair={key:preview[key] for key in pair}
        review_id="e"*32
        assert post(owner,"request",**pair).json()["review_valid"]
        # Same role restored later does not restore prior consent.
        grant(events, "43", False)
        grant(events, "43", True)
        stale = post(owner, "status").json()
        assert not stale["review_valid"] and not stale["both_accounts_confirmed"]
        assert post(target, "confirm", preview_fingerprint=pair["preview_fingerprint"]).status_code == 409
        # A fresh request also expires, with no further effect.
        preview = http.get("/business-workspace/team/account-consolidation?source_user_id=42&target_user_id=43",
                           headers={"X-API-Key": owner}).json()
        review_id = "f" * 32
        fresh = post(owner, "request", **{key: preview[key] for key in pair}).json()
        with monkeypatch.context() as clock:
            clock.setattr(time, "time", lambda: fresh["expires_at_ms"] / 1000)
            assert not post(owner, "status").json()["review_valid"]
            assert post(source, "confirm", preview_fingerprint=fresh["preview_fingerprint"]).status_code == 409

        # Archive the exact business while another active organization exists in the same scope.
        registry=OrganizationRegistry(event_store=events,idempotency_store=InMemoryIdempotencyStore())
        registry.create(tenant_id="t1",business_id="b1",organization_id="child",idempotency_key="child")
        registry.archive(tenant_id="t1",business_id="b1",organization_id="b1",idempotency_key="archive")
        assert post(owner,"status").status_code==403
        assert post(source,"participant_status").status_code==403
        assert post(target,"confirm",preview_fingerprint=fresh["preview_fingerprint"]).status_code==403
