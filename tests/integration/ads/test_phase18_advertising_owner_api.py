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


def _signed_creative_owner(tmp_path, *, tenant="tenant-one", business="business-one", subject="owner-1", events=None):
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
    events = MemoryEventStore() if events is None else events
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

@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_creative_download_serializes_current_role_revocation(tmp_path, monkeypatch, backend):
    import base64
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import APIRouter

    from application.business_flows import visual_creatives as vc
    from application.decisioning.authenticated_command import durable_experiment_owner
    from core.events.log import EventLog
    from runtime._internal.effects_domains.admin_state_support import perform_admin_toggle
    from runtime.platform.event_store.postgres_event_store import PostgresEventStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory = (lambda: PostgresEventStore(dsn, enabled=True)) if backend == "postgres" else (lambda: SqliteEventStore(str(tmp_path / "creative.sqlite")))
    tenant, business, actor = "creative-lock-" + uuid4().hex, "one-business", "one-owner"
    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED", "true")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    entered, release, off_started, off_done = Event(), Event(), Event(), Event()
    reads = []
    raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAO+jR80AAAAASUVORK5CYII=")
    with factory() as store:
        auth, _, headers = _signed_creative_owner(tmp_path, tenant=tenant, business=business, subject=actor, events=store)
        receipt, prepared = vc.gen_prepare(vc.GenLedger(), actor, request_text="Approved synthetic image", brand_context="",
            country_code="RU", provider_payload_json='{"kind":"image"}', now_ms=1000, business_id=business)
        ledger = vc.gen_replay(prepared)
        _, begin = vc.gen_begin_submission(ledger, actor, receipt.id, now_ms=2000)
        ledger = vc.gen_replay(begin, into=ledger)
        _, completion = vc.gen_remember_job(ledger, actor, receipt.id, source_job_id="fixture-image", provider_status="succeeded",
            provider_error_code="", now_ms=3000)
        store.append_event({"tenant_id": tenant, "event_type": "event_series@v1", "user_id": actor,
            "payload": {"step": "batch", "business_id": business, "facts": prepared + begin + completion}})
    def reader(*, job_id, tenant_id):
        assert (job_id, tenant_id) == ("fixture-image", tenant)
        reads.append(job_id)
        entered.set()
        assert release.wait(10)
        return raw, "image/png"
    path = "/business-workspace/commercial/advertising/creatives/library/" + receipt.id + "/download"
    def download():
        with factory() as store:
            app, router = FastAPI(), APIRouter()
            module.register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=None,
                event_store=store, visual_asset_reader=reader)
            app.include_router(router)
            return TestClient(app, base_url="https://testserver").get(path, headers=headers)
    def revoke():
        with factory() as store:
            off_started.set()
            result = perform_admin_toggle(SimpleNamespace(event_store=store), decision_id=uuid4().hex, correlation_id=uuid4().hex,
                tenant_id=tenant, admin_id="fixture-root", target_user_id=actor, field_name="role", field_value="owner", enabled=False,
                notify_text=None, notify_reply_markup=None, callback_query_id=None, channel="web", channel_policy=None,
                event_log=EventLog(store, tenant=tenant), scope_business_id=business)
            off_done.set()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(download)
        try:
            assert entered.wait(10), "signed existing-receipt read did not start"
            second = pool.submit(revoke)
            assert off_started.wait(5)
            assert not off_done.wait(.25), "role revoked while protected reader held role authority"
            with factory() as store:
                assert durable_experiment_owner(store, tenant, business, actor)
        finally:
            release.set()
        result = first.result(timeout=15)
        assert result.status_code in {200, 403}, result.text
        if result.status_code == 200:
            assert result.content == raw
        else:
            assert result.content != raw
        assert second.result(timeout=15)["ok"] and off_done.is_set()
    with factory() as store:
        assert not durable_experiment_owner(store, tenant, business, actor)
    assert download().status_code == 403
    assert reads == ["fixture-image"]


@pytest.mark.parametrize("backend", ["memory", "sqlite", "postgres"])
def test_owner_creative_library_abstains_when_variants_share_publication_job(tmp_path, monkeypatch, backend):
    import os
    from contextlib import nullcontext
    from uuid import uuid4

    from fastapi import APIRouter

    from application.business_flows import creative_trials as ct
    from runtime.platform.event_store.postgres_event_store import PostgresEventStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    stores = {"memory": lambda: nullcontext(None), "sqlite": lambda: SqliteEventStore(str(tmp_path / "creative-trial.sqlite")),
              "postgres": lambda: PostgresEventStore(dsn, enabled=True)}
    tenant, business = "creative-trial-" + uuid4().hex, "business-one"
    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED", "true")
    with stores[backend]() as store:
        auth, events, headers = _signed_creative_owner(tmp_path, tenant=tenant, business=business, events=store)
        valid = ct.record("2026-10-01|2026-10-14|A:j1:5000:200:80:10;B:j2:5000:200:2:1", now_ms=1000)
        shared = ct.record("2026-10-01|2026-10-14|A:shared:5000:200:80:10;B:shared:5000:200:2:1", now_ms=2000)
        foreign = ct.record("2026-10-01|2026-10-14|A:foreign1:5000:200:80:10;B:foreign2:5000:200:2:1", now_ms=3000)
        for fact, business_id in ((valid, business), (shared, business), (foreign, "other-business")):
            events.append_event({"tenant_id": tenant, "user_id": "owner-1", "event_type": "business_admin@v1",
                                 "payload": {**fact, "tenant_id": tenant, "business_id": business_id}})
        router = APIRouter()
        module.register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=object(), event_store=events)
        app = FastAPI()
        app.include_router(router)
        api = TestClient(app, base_url="https://testserver")
        result = api.get("/business-workspace/commercial/advertising/creatives/library", headers=headers)
        assert result.status_code == 200
        data = result.json()
        assert data["spend_authorized"] is False and data["apply_requires_review"] is True
        trials = {item["trial_id"]: item for item in data["trials"]}
        assert set(trials) == {valid["trial_id"], shared["trial_id"]}
        assert trials[valid["trial_id"]]["status"] == "ready" and trials[valid["trial_id"]]["winner_variant_id"] == "A"
        assert trials[shared["trial_id"]]["status"] == "attribution_not_ready" and trials[shared["trial_id"]]["winner_variant_id"] is None


@pytest.mark.parametrize("backend", ["memory", "sqlite", "postgres"])
def test_creative_library_shows_scoped_post_publication_contacts_not_paid_conversions(tmp_path, monkeypatch, backend):
    import os
    from contextlib import nullcontext
    from datetime import UTC, datetime
    from uuid import uuid4

    from fastapi import APIRouter

    from application.business_flows import creative_trials as ct
    from application.business_flows import promotions
    from runtime.platform.event_store.postgres_event_store import PostgresEventStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    stores = {"memory": lambda: nullcontext(None), "sqlite": lambda: SqliteEventStore(str(tmp_path / "creative-observation.sqlite")),
              "postgres": lambda: PostgresEventStore(dsn, enabled=True)}
    tenant, business = "creative-observation-" + uuid4().hex, "business-one"
    base = "https://fixture.example"
    monkeypatch.setenv("BAI_AD_CREATIVE_LIBRARY_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", base)
    start = int(datetime(2026, 10, 5, tzinfo=UTC).timestamp() * 1000)
    scope = {"tenant_id": tenant, "business_id": business, "scope_type": "BUSINESS"}
    with stores[backend]() as store:
        auth, events, headers = _signed_creative_owner(tmp_path, tenant=tenant, business=business, events=store)
        def record(event_type, at, **payload):
            events.append_event({"tenant_id": tenant, "user_id": "owner-1", "event_type": event_type,
                                 "timestamp_ms": at, "payload": {"tenant_id": tenant, "business_id": business, **payload}})
        def publication(job, token, object_id, *, business_id=business):
            common = {"draft_id": job, "business_id": business_id}
            record("business_admin@v1", start, **common, step="ad_drafted", title="Draft", text="Text", url=promotions.public_url(base, token))
            record("business_admin@v1", start + 1, **common, step="ad_target_selected", account_id="account", campaign_id="1", ad_group_id="2")
            record("business_admin@v1", start + 2, **common, step="ad_publish_authorized", provider="yandex_direct",
                   gateway="bootstrap.ads_write_gateway.submit_reviewed_ad_publication",
                   publication={"status": "pending", "provider_object_id": object_id})
            record("business_admin@v1", start + 3, **common, step="ad_publication_checked",
                   publication={"status": "verified", "provider_object_id": object_id})
        def promotion(pid, token):
            record("bookings@v1", start - 100, step="promotion_saved", promotion_id=pid, slot_id=pid+"-slot",
                   channel="website", source_token=token, scope_type="BUSINESS", commercial_scope=scope)
        def touch(pid, token, customer, at, step="promotion_opened", **extra):
            record("bookings@v1", at, step=step, promotion_id=pid, slot_id=pid+"-slot", source_token=token,
                   customer_id=customer, commercial_scope=scope, **extra)
        a, b = "token-A-123456", "token-B-123456"
        promotion("promo-a", a)
        promotion("promo-b", b)
        publication("job-a", a, "1")
        publication("job-b", b, "2")
        publication("foreign-copy", a, "3", business_id="foreign")
        touch("promo-a", a, "pre-publication", start + 2)
        touch("promo-a", a, "customer-a", start + 10)
        touch("promo-a", a, "customer-a", start + 11, "booked")
        touch("promo-a", a, "customer-a", start + 12)
        touch("promo-b", b, "customer-b", start + 10)
        touch("promo-a", a, "cross-arm", start + 10)
        touch("promo-b", b, "cross-arm", start + 10)
        touch("promo-b", b, "missing-time", 0)
        touch("promo-b", b, "foreign-private", start + 15, business_id="foreign")
        touch("promo-b", "wrong-token-123", "wrong-token-private", start + 15)
        trial = ct.record("2026-10-01|2026-10-14|A:job-a:5000:200:80:10;B:job-b:5000:200:2:1", now_ms=start)
        record("business_admin@v1", start, **trial)
        router = APIRouter()
        module.register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=object(), event_store=events)
        app = FastAPI()
        app.include_router(router)
        api = TestClient(app, base_url="https://testserver")
        path = "/business-workspace/commercial/advertising/creatives/library"
        response = api.get(path, headers=headers)
        assert response.status_code == 200
        data = response.json()
        (row,) = data["trials"]
        observed = row["promotion_observation"]
        assert observed["basis"] == "scoped_post_publication_promotion_contacts"
        assert observed["causality_proven"] is False and observed["paid_conversions_verified"] is False
        assert observed["recommendation_authorized"] is False and data["spend_authorized"] is False
        assert observed["ambiguous_contacts"] == 1
        by_variant = {x["variant_id"]: x for x in observed["variants"]}
        assert (by_variant["A"]["contacts"], by_variant["A"]["bookings"]) == (1, 1)
        assert (by_variant["B"]["contacts"], by_variant["B"]["bookings"]) == (1, 0)
        assert not any(private in str(data) for private in (a, b, "customer-a", "customer-b", "wrong-token-private", "foreign-private"))
        # A second historical publication with the same acquisition destination prevents arm inference.
        publication("duplicate-destination", a, "4")
        duplicate = api.get(path, headers=headers).json()["trials"][0]["promotion_observation"]
        by_variant = {x["variant_id"]: x for x in duplicate["variants"]}
        assert by_variant["A"]["status"] == "ambiguous_publication"
        assert by_variant["A"]["contacts"] is None and by_variant["A"]["bookings"] is None
