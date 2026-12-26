"""Owner advertising API must return only scoped, unlaunched creative drafts."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi import business_workspace_commercial_routes as module


def _grant_creative_owner(events, tenant, business, subject, enabled=True):
    events.append_event({"tenant_id": tenant, "user_id": "fixture", "event_type": "admin_role_set",
        "payload": {"tenant_id": tenant, "business_id": business, "target_user_id": subject,
                    "role": "owner", "enabled": enabled}})


def _signed_creative_owner(tmp_path, *, tenant="tenant-one", business="business-one", subject="owner-1"):
    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from application.organization.registry import OrganizationRegistry
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.platform.event_store.memory_event_store import MemoryEventStore

    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "creative-keys.json", pepper="fixture"))
    key = policy.issue_owner_session(tenant_id=tenant, business_id=business, subject=subject)[1]
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "creative-audit.jsonl").api_surface_guard)
    events = MemoryEventStore()
    OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore()).create(
        tenant_id=tenant, business_id=business, organization_id=business, name="Business", idempotency_key="create")
    _grant_creative_owner(events, tenant, business, subject)
    return auth, events, {"X-API-Key": key}


@pytest.mark.parametrize("kind", ["image", "video"])
def test_owner_advertising_prepare_requires_scope_and_never_spends(tmp_path, kind):
    auth, events, headers = _signed_creative_owner(tmp_path)
    app = FastAPI()
    from fastapi import APIRouter
    router = APIRouter()
    module.register_business_workspace_commercial_routes(
        router=router, auth_bundle=auth, purchases=object(), event_store=events,
    )
    app.include_router(router)
    response = TestClient(app, base_url="https://testserver").post(
        "/business-workspace/commercial/advertising/creatives/prepare",
        headers=headers,
        json={"campaign_id": "campaign-1", "headline": "Consultation",
              "description": "Book a meeting", "brand_context": "Blue brand",
              "campaign_goal": "Appointments", "kind": kind,
              "formats": ["square", "story"]},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["tenant_id"] == "tenant-one"
    assert payload["business_id"] == "business-one"
    assert payload["draft_only"] is True
    assert payload["generation_submitted"] is False
    assert payload["campaign_launched"] is False
    assert payload["spend_authorized"] is False
    assert len(payload["creatives"]) == 3
    assert all(x["kind"] == kind and x["tenant_id"] == "tenant-one" for x in payload["creatives"])


def test_owner_advertising_rejects_extra_provider_controls(monkeypatch):
    monkeypatch.setattr(module, "business_owner_scope", lambda **kwargs: ("owner", "tenant", "business"))
    from fastapi import APIRouter
    router = APIRouter()
    module.register_business_workspace_commercial_routes(router=router, auth_bundle=None, purchases=None)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).post(
        "/business-workspace/commercial/advertising/creatives/prepare",
        json={"campaign_id": "campaign", "headline": "Name", "description": "Text",
              "brand_context": "Brand", "campaign_goal": "Leads",
              "kind": "image", "formats": ["square"], "launch": True},
    )
    assert response.status_code == 422


def test_owner_advertising_prepare_never_invokes_unaccounted_scene_agent(tmp_path):
    from types import SimpleNamespace

    from fastapi import APIRouter

    auth, events, headers = _signed_creative_owner(tmp_path)
    calls = []

    class Agent:
        def run_task(self, task, ctx):
            calls.append((task.value, ctx.tenant_id, ctx.offer["request"]))
            return SimpleNamespace(json={"subject": "диван", "action": "мастер чистит диван"}, text="")

    body = {"campaign_id": "c", "headline": "Химчистка", "description": "Чистим диваны",
            "brand_context": "Бренд", "campaign_goal": "Заявки", "kind": "image", "formats": ["square"]}
    for agent, expected, requested, status in (
        (Agent(), None, False, "not_requested"),
        (None, None, True, "unavailable"),
        (Agent(), None, True, "unavailable"),
    ):
        router = APIRouter()
        module.register_business_workspace_commercial_routes(
            router=router, auth_bundle=auth, purchases=None, scene_agent=agent, event_store=events,
        )
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app, base_url="https://testserver")
        response = client.post("/business-workspace/commercial/advertising/creatives/prepare", headers=headers, json={**body, "use_ai": requested})
        assert response.status_code == 200, response.text
        assert response.json()["ai_scene_status"] == status
        assert response.json()["generation_submitted"] is False
        creatives = response.json()["creatives"]
        direction = dict(creatives[0]["visual_direction"])
        assert direction.get("action") == expected and direction["subject"]
    _grant_creative_owner(events, "tenant-one", "business-one", "owner-1", False)
    for want_ai in (True, False):
        response = client.post("/business-workspace/commercial/advertising/creatives/prepare", headers=headers, json={**body, "use_ai": want_ai})
        assert response.status_code == 403 and "creatives" not in response.json()
    assert calls == []


def test_existing_generation_download_uses_signed_scope_and_canonical_receipt(tmp_path, monkeypatch):
    import base64
    from types import SimpleNamespace

    from fastapi import APIRouter

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from application.business_flows import visual_creatives as vc
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from runtime.platform.event_store.memory_event_store import MemoryEventStore

    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED", "true")
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="visual-test")
    policy = ApiKeyPolicy(store=keys)
    def session(tenant="tenant-a", business="business-a", subject="owner-a"):
        return policy.issue_owner_session(tenant_id=tenant, business_id=business, subject=subject)[1]
    owner, foreign, peer, other_tenant = session(), session(business="business-b"), session(subject="owner-b"), session(tenant="tenant-b")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "security-audit.jsonl").api_surface_guard)
    events = MemoryEventStore()
    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore

    registry = OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
    for tenant, business in (("tenant-a", "business-a"), ("tenant-a", "business-b"), ("tenant-b", "business-a")):
        registry.create(tenant_id=tenant, business_id=business, organization_id=business, name="Business", idempotency_key=f"{tenant}:{business}")
        _grant_creative_owner(events, tenant, business, "owner-a")
    _grant_creative_owner(events, "tenant-a", "business-a", "owner-b")
    receipt, prepared = vc.gen_prepare(vc.GenLedger(), "owner-a", request_text="Approved image", brand_context="",
        country_code="RU", provider_payload_json='{"kind":"image"}', now_ms=1000, business_id="business-a")
    ledger = vc.gen_replay(prepared)
    _, begin = vc.gen_begin_submission(ledger, "owner-a", receipt.id, now_ms=2000)
    ledger = vc.gen_replay(begin, into=ledger)
    _, complete = vc.gen_remember_job(ledger, "owner-a", receipt.id, source_job_id="stored-image", provider_status="succeeded",
        provider_error_code="", now_ms=3000)
    def record(facts, business="business-a"):
        events.append_event({"tenant_id":"tenant-a","event_type":"event_series@v1","user_id":"owner-a",
            "timestamp_ms":4000+len(events),"payload":{"step":"batch","business_id":business,"facts":facts}})
    record(prepared + begin + complete)
    raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR80AAAAASUVORK5CYII=")
    reads=[]
    status={"id":"stored-image","scope_id":"tenant-a","kind":"image","status":"succeeded","mime_type":"image/png","asset_ready":True}
    def read_job(method,path,payload,**kwargs):
        reads.append((method,path,payload))
        assert method=="GET" and path.endswith("/stored-image") and payload=={"scope_id":"tenant-a"}
        return dict(status)
    def read_asset(job,tenant,transport):
        reads.append(("bytes",job,tenant))
        assert (job,tenant)==("stored-image","tenant-a")
        return raw
    from runtime._internal.effects_clients import visual_gateway_client
    monkeypatch.setattr(visual_gateway_client, "visual_gateway_json", read_job)
    monkeypatch.setattr(visual_gateway_client, "visual_image_bytes", read_asset)
    from runtime.executor_api_support import read_stored_owner_visual_image
    router=APIRouter()
    module.register_business_workspace_commercial_routes(router=router,auth_bundle=auth,purchases=SimpleNamespace(),
        event_store=events,visual_asset_reader=read_stored_owner_visual_image)
    app=FastAPI()
    app.include_router(router)
    api=TestClient(app,base_url="https://testserver")
    base="/business-workspace/commercial/advertising/creatives/library"
    path=f"{base}/{receipt.id}/download"
    def headers(key):
        return {"X-API-Key":key}
    assert api.get(path).status_code==401
    # An unavailable independent order registry must not break canonical
    # creative receipt access or be silently treated as an empty order owner.
    orders = api.get("/business-workspace/commercial/orders", headers=headers(owner))
    assert orders.status_code == 503 and orders.json()["detail"] == "commercial_order_authority_unconfigured"
    for key in (foreign,peer,other_tenant):
        assert api.get(base,headers=headers(key)).json()["owned_images"]==[]
        assert api.get(path,headers=headers(key)).status_code==404
    assert api.get(base+"/stored-image/download",headers=headers(owner)).status_code==404
    assert not reads
    library=api.get(base,headers=headers(owner)).json()
    assert library["owned_images"]==[{"receipt_id":receipt.id,"title":"Approved image","status":"succeeded"}]
    assert "stored-image" not in str(library)
    actual=api.get(path,headers=headers(owner))
    assert actual.status_code==200 and actual.content==raw
    assert actual.headers["content-disposition"].startswith("attachment;") and actual.headers["cache-control"]=="private, no-store"
    assert actual.headers["x-content-type-options"]=="nosniff"
    assert [r[0] for r in reads]==["GET","bytes"]
    for field,bad in (("scope_id","tenant-b"),("id","another-job"),("mime_type","text/html"),("status","running"),("kind","video")):
        old=status[field]
        status[field]=bad
        assert api.get(path,headers=headers(owner)).status_code==409
        status[field]=old
    monkeypatch.setattr(visual_gateway_client, "visual_image_bytes", lambda *args: b"<svg>unsafe</svg>")
    assert api.get(path,headers=headers(owner)).status_code==409
    # Revocation of the live durable role, despite a still-valid signed key.
    _grant_creative_owner(events, "tenant-a", "business-a", "owner-a", False)
    reads.clear()
    assert api.get(base,headers=headers(owner)).status_code==403
    assert api.get(path,headers=headers(owner)).status_code==403 and not reads
    _grant_creative_owner(events, "tenant-a", "business-a", "owner-a")
    def revoke_role(job,tenant,transport):
        _grant_creative_owner(events, "tenant-a", "business-a", "owner-a", False)
        return raw
    monkeypatch.setattr(visual_gateway_client, "visual_image_bytes", revoke_role)
    assert api.get(path,headers=headers(owner)).status_code==403
    _grant_creative_owner(events, "tenant-a", "business-a", "owner-a")
    # Receipt deletion after the read must also invalidate the response.
    def revoke(job,tenant,transport):
        record([{"step":"gen_deleted","id":receipt.id}])
        return raw
    monkeypatch.setattr(visual_gateway_client, "visual_image_bytes", revoke)
    assert api.get(path,headers=headers(owner)).status_code==404
    assert api.get(base,headers=headers(owner)).json()["owned_images"]==[]
    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED","false")
    assert api.get(path,headers=headers(owner)).status_code==404
