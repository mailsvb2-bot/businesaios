"""P1-36: web recovery view (uncertain / cancelled / recovered / terminally rejected) + Telegram dead-letter."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from adapters.api.fastapi import control_plane_routes
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from reliability.recovery_orchestrator import RECOVERY_ALLOWED_ACTIONS, classify_provider_recovery
from tests.unit.adapters.test_control_plane_routes_coverage_wave5 import FakePrincipal, FakeRequest, FakeRequestContext, _build_router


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
