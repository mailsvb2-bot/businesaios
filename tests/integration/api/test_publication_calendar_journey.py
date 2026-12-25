"""The calendar's single fact owner survives transport loss, restarts and stale buttons."""
from __future__ import annotations

import secrets
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_publication_routes import register_publication_calendar
from application.organization.registry import OrganizationRegistry, set_business_timezone
from core.policies.telegram.router import handle
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding

TENANT, BUSINESS, ACTOR = "tenant-a", "business-a", "owner-a"
NOW = 1_800_000_000_000


def grant(store, *, business=BUSINESS, actor=ACTOR, enabled=True):
    store.append_event({"tenant_id": TENANT, "user_id": "workspace-admin", "event_type": "admin_role_set",
                        "payload": {"tenant_id": TENANT, "target_user_id": actor, "business_id": business,
                                    "role": "owner", "enabled": enabled}})


def test_native_calendar_reopens_on_signed_web_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", "1")
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", secrets.token_hex(24))
    path = str(tmp_path / "events.db")
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-pepper"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    def headers(actor, business):
        _, key = policy.issue_owner_session(tenant_id=TENANT, business_id=business, subject=actor)
        return {"X-API-Key": key}
    owner, other, unaffiliated = headers(ACTOR, BUSINESS), headers("owner-b", "business-b"), headers("alien", BUSINESS)
    wrong_business = headers("owner-b", BUSINESS)
    replies = []
    def route(store, raw, *, channel="telegram", transport=True):
        cmd, _, arg = raw.partition(" ")
        update = dict(cmd=cmd, args=arg, text=raw) if raw.startswith("/") else dict(callback_data=raw, callback_query_id="cb")
        ctx = make_ctx(user_id=ACTOR, tenant=TENANT, roles=["owner"], product={"product_id": "organization_platform"},
                       settings={"sales:business": {"business_id": BUSINESS}}, **update)
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "business_admin@v1" and payload["business_id"] == BUSINESS
        decision = SimpleNamespace(action=action, decision_id=uuid4().hex, correlation_id=uuid4().hex, payload=payload)
        def record(**kw):
            store.append_event({"tenant_id": TENANT, **kw})
            return {"ok": True}
        def send(**kw):
            replies.append(kw)
            assert not kw.get("track_event_type")
            return {"ok": transport, "router_evidence": {"source": channel, "message_id": len(replies)} if transport else {}}
        return handle_business_admin({**payload, "tenant_id": TENANT, "channel": channel},
                     SimpleNamespace(send_message=send, track_event=record), SimpleNamespace(decision=decision), event_store=store, now_ms=NOW)
    def button(prefix):
        return next(b["callback_data"] for row in replies[-1]["reply_markup"]["inline_keyboard"]
                    for b in row if b["callback_data"].startswith(prefix))
    with SqliteEventStore(path) as store:
        for business, actor in ((BUSINESS, ACTOR), ("business-b", "owner-b")):
            OrganizationRegistry(event_store=store, idempotency_store=claims).create(
                tenant_id=TENANT, business_id=business, organization_id=business, name=business, idempotency_key=business)
            grant(store, business=business, actor=actor)
        set_business_timezone(OrganizationRegistry(event_store=store, idempotency_store=claims), tenant_id=TENANT,
            business_id=BUSINESS, timezone_name="Europe/Berlin", idempotency_key="calendar-zone", event_metadata={"actor_id": ACTOR})
        assert not route(store, "/post_add vk Анонс | Проверяемый текст", transport=False)["ok"]
    with SqliteEventStore(path) as store:
        app, router = FastAPI(), APIRouter()
        register_publication_calendar(router=router, auth_bundle=auth, event_store=store)
        app.include_router(router)
        base = "/business-workspace/publications"
        with TestClient(app, base_url="https://testserver") as client:
            def read():
                response = client.get(base, headers=owner)
                assert response.is_success, response.text
                assert response.json()["business_timezone"] == "Europe/Berlin"
                return response.json()["publications"][0]
            key = read()["pub_id"]
            assert read()["revision"] == 1
            assert client.get(base, headers=other).json()["publications"] == []
            assert client.get(base, headers=unaffiliated).status_code == 403
            assert client.get(base, headers=wrong_business).status_code == 403
            monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "0")
            assert client.get(base, headers=wrong_business).status_code == 403
            monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
            route(store, f"/posts {key}")
            schedule = button("cpp:schedule_help:")
            route(store, schedule)
            assert f"/post_schedule {key} v1" in replies[-1]["text"]
            first = f"/post_schedule {key} v1 16.01.2090 10:00"
            route(store, first)
            assert read()["revision"] == 2
            assert read()["scheduled_ms"] == int(datetime(2090, 1, 16, 10, tzinfo=ZoneInfo("Europe/Berlin")).timestamp() * 1000)
            route(store, f"/posts {key}")
            stale = button("cpp:unschedule:")
            route(store, button("cpp:cancel_confirm:"))
            old_confirm = button("cpp:cancel:")
            route(store, f"/post_schedule {key} v2 17.01.2090 10:00")
            route(store, f"/post_schedule {key} v3 16.01.2090 10:00")
            assert read()["revision"] == 4
            route(store, stale)
            route(store, old_confirm)
            assert read()["revision"] == 4 and read()["status"] == "scheduled"
            route(store, f"/post_schedule {key} v4 16.01.2090 10:00")
            assert read()["revision"] == 4
            route(store, f"/posts {key}")
            route(store, button("cpp:cancel_confirm:"))
            route(store, button("cpp:cancel:"))
            assert read()["status"] == "cancelled" and read()["revision"] == 5
            assert read()["published_ms"] is None
            grant(store, enabled=False)
            assert client.get(base, headers=owner).status_code == 403
            assert not route(store, f"/posts {key}")["ok"]
