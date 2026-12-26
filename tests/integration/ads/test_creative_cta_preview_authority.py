"""Fresh CTA pure-preview compatibility, without broadening canonical ownership."""
from __future__ import annotations

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from adapters.api.fastapi.public_site_routes import _OWNER_ACCOUNT_COOKIE, register_public_site_routes
from application.organization.projector import OrganizationProjector
from application.organization.registry import OrganizationRegistry
from core.admin.roles_read_model import role_grants
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tenancy.tenant_registry import InMemoryTenantRegistry


def test_fresh_cta_preview_bound_to_account_and_no_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED", "true")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    calls = []

    class NoAI:
        def run_task(self, *args, **kwargs):
            calls.append("model")
            raise AssertionError("CTA preview must never invoke model")

    def read_asset(**kwargs):
        calls.append("asset")
        raise AssertionError("CTA must never read asset")

    with SqliteEventStore(str(tmp_path / "events.sqlite")) as store:
        app, router = FastAPI(), APIRouter()
        register_public_site_routes(router=router, enforce_public_security=lambda **_: None,
            auth_bundle=auth, tenant_registry=InMemoryTenantRegistry())
        register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=None,
            event_store=store, scene_agent=NoAI(), visual_asset_reader=read_asset)
        app.include_router(router)
        base = "/business-workspace/commercial/advertising/creatives"
        body = {"campaign_id": "c", "headline": "Title", "description": "Description", "brand_context": "Brand",
                "campaign_goal": "Leads", "kind": "image", "formats": ["square"]}

        with TestClient(app, base_url="https://testserver") as client, TestClient(app, base_url="https://testserver") as foreign:
            def signup(browser):
                result = browser.post("/public-site/cta/start", json={"business_name": "Synthetic", "goal": "growth",
                    "autonomy_mode": "advisor", "selected_providers": []})
                assert result.status_code == 200, result.text
                return result.json()

            cta, other = signup(client), signup(foreign)
            t, b = cta["tenant_id"], cta["business_id"]
            headers = {"X-API-Key": cta["owner_session"]["api_key"]}
            cookie = client.cookies.get(_OWNER_ACCOUNT_COOKIE)
            binding = policy.resolve_owner_account_session_binding(resume_key=cookie)
            assert binding is not None
            actor = binding[1]
            assert not OrganizationProjector(store).business_ids(tenant_id=t)
            assert role_grants(store, tenant_id=t) == {}

            def prepare(browser=client, **extra):
                return browser.post(base + "/prepare", headers=headers, json={**body, **extra})

            success = prepare()
            assert success.status_code == 200, success.text
            result = success.json()
            assert result["business_id"] == b and len(result["creatives"]) == 3
            assert result["ai_scene_status"] == "not_requested" and result["draft_only"]
            assert not result["generation_submitted"] and not result["campaign_launched"] and not result["spend_authorized"]
            assert prepare().json()["creatives"] == result["creatives"]
            assert prepare(foreign).status_code == 403
            with TestClient(app, base_url="https://testserver") as no_cookie:
                assert prepare(no_cookie).status_code == 403
            # A signed synthetic business token by itself does not prove that the CTA belongs to this account.
            forgery = policy.issue_owner_session(tenant_id=t, business_id="unowned", subject=actor)[1]
            assert client.post(base + "/prepare", headers={"X-API-Key": forgery}, json=body).status_code == 403
            assert prepare(use_ai=True).status_code == 403
            assert prepare(commercial_scope={"tenant_id": t, "business_id": b, "scope_type": "BUSINESS"}).status_code == 403
            assert client.get(base + "/library", headers=headers).status_code == 403
            assert client.get(base + "/library/unknown/download", headers=headers).status_code == 403
            assert not calls
            # A separate CTA in another tenant remains independent, never grants foreign ownership.
            assert other["tenant_id"] != t
            other_t, other_b = other["tenant_id"], other["business_id"]
            other_headers = {"X-API-Key": other["owner_session"]["api_key"]}
            assert foreign.post(base + "/prepare", headers=other_headers, json=body).status_code == 200
            other_registry = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
            other_registry.create(tenant_id=other_t, business_id=other_b, organization_id=other_b, name="Synthetic", idempotency_key="other-create")
            assert foreign.post(base + "/prepare", headers=other_headers, json=body).status_code == 403
            other_registry.archive(tenant_id=other_t, business_id=other_b, organization_id=other_b, idempotency_key="other-archive")
            assert role_grants(store, tenant_id=other_t) == {}
            assert foreign.post(base + "/prepare", headers=other_headers, json=body).status_code == 403
            assert not OrganizationProjector(store).business_ids(tenant_id=t)
            assert role_grants(store, tenant_id=t) == {}

            def role(enabled):
                store.append_event({"tenant_id": t, "user_id": "fixture", "event_type": "admin_role_set",
                    "payload": {"tenant_id": t, "business_id": b, "target_user_id": actor, "role": "owner", "enabled": enabled}})

            # Even a disabled-only grant is durable history and must not restore onboarding authority.
            role(False)
            assert prepare().status_code == 403
            registry = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
            registry.create(tenant_id=t, business_id=b, organization_id=b, name="Synthetic", idempotency_key="create")
            role(True)
            assert prepare().status_code == 200
            role(False)
            assert prepare().status_code == 403
            registry.archive(tenant_id=t, business_id=b, organization_id=b, idempotency_key="archive")
            assert prepare().status_code == 403
            assert not calls
