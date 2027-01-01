"""P1-36: web recovery view (uncertain / cancelled / recovered / terminally rejected) + Telegram dead-letter."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from adapters.api.fastapi import control_plane_routes
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from reliability.recovery_orchestrator import RECOVERY_ALLOWED_ACTIONS, classify_provider_recovery
from tests.unit.adapters.test_control_plane_routes_coverage_wave5 import (
    FakePrincipal,
    FakeRequest,
    FakeRequestContext,
    _build_router,
)


def test_classifier_is_conservative():
    assert classify_provider_recovery(job={"state": "succeeded", "attempts": 1}, truth=(True, False, False)) is None
    assert classify_provider_recovery(job={"state": "succeeded", "attempts": 3}, truth=(True, False, False)) == "recovered"
    assert classify_provider_recovery(truth=(False, False, True)) == "terminally_rejected"
    assert classify_provider_recovery(truth=(False, True, False)) == "uncertain"
    assert classify_provider_recovery(job={"state": "dead_letter", "attempts": 5}) == "uncertain"  # no history: unknown
    assert classify_provider_recovery(job={"state": "cancelled"}) == "cancelled"
    assert classify_provider_recovery(job={"state": "pending", "attempts": 0}) is None
    assert "resend" not in str(RECOVERY_ALLOWED_ACTIONS) and RECOVERY_ALLOWED_ACTIONS["recovered"] == ()


class Handlers(ProviderAdminRouteHandlers):
    def __init__(self):
        pass

    def list_provider_catalog(self, **_):
        return {"providers": [{"provider_key": "telegram_bot", "connected": True}, {"provider_key": "vk", "connected": True},
                              {"provider_key": "email_connector", "connected": False}]}

    def list_provider_queue_jobs(self, *, provider_key, **_):
        if provider_key == "vk":
            raise RuntimeError("down")
        return {"jobs": [{"job_id": "j1", "state": "succeeded", "attempts": 3}, {"job_id": "j2", "state": "cancelled", "attempts": 0, "payload": {"operation": "message_send"}},
                         {"job_id": "j3", "state": "dead_letter", "attempts": 6}, {"job_id": "j4", "state": "succeeded", "attempts": 1}]}

    def list_provider_sync_history(self, **_):
        # main: a message id proves acceptance only; recovered/done needs verified delivery evidence
        ok = {"accepted": True, "status": "live_executed", "parsed_response": {"resource_id": "m1", "delivery_state": "delivered"}}
        return {"history": [{**ok, "queue_job_id": "j1", "operation": "message_send"}, {**ok, "queue_job_id": "j4"},
                            {"queue_job_id": "j5", "status": "provider_rejected", "accepted": False, "error": {"category": "terminal_rejection"}}]}


def test_handler_groups_business_recovery_and_hides_telegram_dead_letter():
    view = Handlers().get_recovery(tenant_id="t1", business_id="b1")
    ids = {k: [r["job_id"] for r in v] for k, v in view["groups"].items()}
    assert ids["recovered"] == ["j1"] and ids["cancelled"] == ["j2"] and "j3" in ids["uncertain"] and "j4" not in str(ids)
    assert view["unavailable_providers"] == ["vk"]
    assert view["telegram_dead_letter"]["visible"] is False  # per bot token: platform operators only
    assert all(r["allowed_actions"] == list(RECOVERY_ALLOWED_ACTIONS[k]) for k, v in view["groups"].items() for r in v)


@pytest.mark.asyncio
async def test_telegram_dead_letter_route_is_platform_only_and_read_only(monkeypatch, tmp_path):
    router, _ = _build_router(monkeypatch)
    route = next(r for r in router.routes if getattr(r, "path", "") == "/control-plane/recovery/telegram-dead-letter")
    monkeypatch.setenv("BAI_WEB_RECOVERY_ENABLED", "1")
    owner = FakePrincipal(roles=())
    monkeypatch.setattr(control_plane_routes, "authorize_request", lambda **_: (FakeRequestContext(), owner))
    with pytest.raises(HTTPException) as denied:
        await route.endpoint(FakeRequest())
    assert denied.value.status_code == 403
    monkeypatch.setattr(control_plane_routes, "authorize_request", lambda **_: (FakeRequestContext(), FakePrincipal()))  # SYSTEM
    import runtime.boot.env as boot_env
    import runtime.platform.telegram_inbox as inbox_mod
    monkeypatch.setattr(boot_env, "resolve_telegram_bot_token", lambda: "123:abc")
    monkeypatch.setattr(inbox_mod, "_get_db_path", lambda: tmp_path / "inbox.sqlite")
    inbox = inbox_mod.TelegramInbox("123:abc")
    inbox.stage([{"update_id": 7, "message": {"text": "секрет"}}])
    for _ in range(inbox_mod.DEFAULT_MAX_ATTEMPTS):
        inbox.failed(7, RuntimeError("boom"))
    out = await route.endpoint(FakeRequest())
    assert out["counts"]["dead_letter"] == 1 and out["dead_letters"][0]["update_id"] == 7
    assert "секрет" not in str(out) and out["requeue"] == "operator_tool_only"
    monkeypatch.delenv("BAI_WEB_RECOVERY_ENABLED")
    with pytest.raises(HTTPException) as off:
        await route.endpoint(FakeRequest())
    assert off.value.status_code == 404


def test_owner_route_is_flagged(monkeypatch):
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    import adapters.api.fastapi.business_workspace_provider_routes as routes
    monkeypatch.setattr(routes, "_workspace_scope", lambda **_: (SimpleNamespace(actor_id="o"), "t1", "b1"))
    seen = {}
    router = APIRouter()
    routes.register_business_workspace_provider_routes(router=router, auth_bundle=None, provider_admin_handlers=SimpleNamespace(get_recovery=lambda **kw: seen.update(kw) or {"groups": {}}))
    app = FastAPI()
    app.include_router(router)
    http = TestClient(app)
    monkeypatch.delenv("BAI_WEB_RECOVERY_ENABLED", raising=False)
    assert http.get("/business-workspace/recovery").status_code == 404
    monkeypatch.setenv("BAI_WEB_RECOVERY_ENABLED", "1")
    assert http.get("/business-workspace/recovery").json() == {"groups": {}} and seen == {"tenant_id": "t1", "business_id": "b1"}


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_signed_owner_provider_queue_projection_keeps_scheduled_claimed_and_recovery_history(tmp_path, monkeypatch, backend):
    import os
    from datetime import UTC, datetime, timedelta
    from urllib.parse import urlparse

    from fastapi.testclient import TestClient

    from application.business_autonomy.provider_admin_contract import ProviderActivationStatus
    from application.business_autonomy.provider_admin_service import ProviderAdminService
    from application.business_autonomy.provider_catalog import provider_map
    from bootstrap.http_boot_surface import build_http_boot_surface
    from runtime.business_autonomy.bootstrap import build_business_autonomy_guarded_service
    from runtime.business_autonomy.provider_queue_execution import _queue_store_path
    from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
    from runtime.queue.job_contract import JobRecord, JobState
    from runtime.queue.job_store_sqlite import SqliteJobStore

    monkeypatch.chdir(tmp_path)
    for name, value in {
        "APP_PROFILE": "api", "APP_ENV": "dev", "ENV": "dev", "STORAGE_BACKEND": backend,
        "HOME": tmp_path, "BUSINESAIOS_HOME": tmp_path / "runtime", "XDG_CONFIG_HOME": tmp_path / "config",
        "APP_RUNTIME_DATA_DIR": tmp_path / "runtime", "BUSINESAIOS_DATA_DIR": tmp_path / "runtime", "DATA_DIR": tmp_path / "data",
        "BUSINESAIOS_API_KEY_STORE_PATH": tmp_path / "api_keys.json", "BUSINESAIOS_TENANT_REGISTRY_PATH": tmp_path / "tenant_registry.json",
        "API_CONTROL_PLANE_API_KEY_PEPPER": "ordinary-provider-queue-proof", "BUSINESAIOS_ALLOW_NETWORK": "0",
        "BAI_WEB_RECOVERY_ENABLED": "1", "BAI_COMMUNICATIONS_CENTER_ENABLED": "1",
    }.items():
        monkeypatch.setenv(name, str(value))
    if backend == "postgres":
        dsn = os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
        monkeypatch.setenv("POSTGRES_DSN", dsn)
        monkeypatch.setenv("BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE", "1")
    surface = build_http_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    assert type(store).__name__ == ("PostgresEventStore" if backend == "postgres" else "SqliteEventStore")
    with TestClient(surface.http_app, base_url="https://testserver") as client:
        response = client.post("/public-site/cta/start", json={"business_name": "Queue Owner", "industry": "services",
            "city": "Test", "goal": "growth", "selected_providers": [], "autonomy_mode": "advisor"})
        assert response.status_code == 200, response.text
        owner = response.json()
        scope = {"tenant_id": owner["tenant_id"], "business_id": owner["business_id"]}
        headers = {"X-API-Key": owner["owner_session"]["api_key"]}
        service = build_business_autonomy_guarded_service(business_id=scope["business_id"], customer_event_store=store)._provider_admin_service
        for key in ("telegram_bot", "vk_messaging"):
            definition = provider_map()[key]
            service.activation_store.put(ProviderActivationStatus(**scope, provider_key=key, connected=True,
                connector_id=definition.connector_id, title=definition.title, channel_kind=definition.channel_kind.value,
                secret_fields_bound=(), last_updated_utc=datetime.now(UTC).isoformat(), governance_enabled=True,
                persistent_surfaces=(), onboarding_ready=True))
        queue = SqliteJobStore(_queue_store_path())
        now = datetime.now(UTC)
        def seed(job_id, provider_key, *, state=JobState.PENDING, attempts=0, priority=50, future=False, operation="message_send"):
            job = JobRecord(tenant_id=scope["tenant_id"], job_id=job_id, queue_name="provider_sync", job_type="provider_sync.dispatch",
                payload={"business_id": scope["business_id"], "provider_key": provider_key, "operation": operation, "payload": {}},
                dedupe_key=job_id, run_at=now + timedelta(days=1 if future else -1), created_at=now,
                updated_at=now, priority=priority, state=state, attempts=attempts)
            queue.put(job)
        for index in range(51):
            seed(f"tg-{index:02}", "telegram_bot", priority=90)
        for index in range(51):
            seed(f"vk-probe-{index:02}", "vk_messaging", priority=90, future=True, operation="health_probe")
        seed("vk-due", "vk_messaging")
        seed("vk-claimed", "vk_messaging")
        assert queue.claim(tenant_id=scope["tenant_id"], job_id="vk-claimed", owner_id="fixture-worker", now=now)
        seed("vk-future", "vk_messaging", attempts=1, future=True)
        seed("vk-cancelled", "vk_messaging", state=JobState.CANCELLED)
        seed("vk-failed", "vk_messaging", state=JobState.FAILED)
        seed("vk-dl", "vk_messaging", state=JobState.DEAD_LETTER, attempts=3)
        seed("vk-recovered", "vk_messaging", state=JobState.SUCCEEDED, attempts=3)
        ProviderSyncHistory().append({**scope, "provider_key": "vk_messaging", "queue_job_id": "vk-recovered",
            "operation": "message_send", "mode": "live", "accepted": True, "status": "live_executed",
            "recorded_at_utc": now.isoformat(), "parsed_response": {"resource_id": "synthetic-receipt", "delivery_state": "delivered"}})
        due = queue.list_due(tenant_id=scope["tenant_id"], queue_name="provider_sync", limit=50, now=now)
        assert len(due) == 50 and all(row.payload["provider_key"] == "telegram_bot" for row in due)
        # No live-runtime construction for persisted history or queue readback.
        def deny_live_runtime(*_args, **_kwargs):
            pytest.fail("ordinary queue/history read constructed provider execution runtime")
        monkeypatch.setattr(ProviderAdminService, "_live_sync_runtime", deny_live_runtime)
        monkeypatch.setattr(ProviderAdminService, "_provider_queue", deny_live_runtime)
        # Genuine signed ordinary dashboard read: no execution or provider I/O.
        recovery = client.get("/business-workspace/recovery", headers=headers)
        assert recovery.status_code == 200, recovery.text
        groups = recovery.json()["groups"]
        ids = {key: {row["job_id"] for row in rows} for key, rows in groups.items()}
        assert ids["cancelled"] == {"vk-cancelled"}
        assert ids["recovered"] == {"vk-recovered"}
        assert ids["uncertain"] == {"vk-dl", "vk-future", "vk-claimed", "vk-failed"}
        comms = client.get("/business-workspace/communications", headers=headers)
        assert comms.status_code == 200, comms.text
        rows = comms.json()
        assert {row["job_id"] for row in rows["retries"]} >= {"vk-future", "vk-claimed"}
        assert service.list_provider_queue_jobs(**scope, provider_key="vk_messaging", limit=1)[0]["job_id"] == "vk-due"
        assert queue.get(tenant_id=scope["tenant_id"], job_id="vk-claimed").state is JobState.CLAIMED
        assert queue.get(tenant_id=scope["tenant_id"], job_id="vk-future").state is JobState.PENDING
