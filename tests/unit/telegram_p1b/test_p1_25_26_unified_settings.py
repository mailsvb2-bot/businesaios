"""P1-25/26: Telegram and web share one business id and the OrganizationRegistry projection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.public_site_routes as routes
from application.organization import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.business_catalog_ops import organization_card


class Events:
    def __init__(self):
        self.events, self.settings = [], {}

    def append_event(self, event):
        self.events.append(dict(event))

    def iter_events(self, *, tenant_id, start_ms=0, event_type=None, **_):
        return (dict(e) for e in self.events if e.get("tenant_id") == tenant_id
                and (event_type is None or e.get("event_type") == event_type))

    def get_setting(self, *, tenant_id, key):
        return self.settings.get((tenant_id, key))


class Intake:
    def read_business_settings(self, *, tenant_id, business_id):
        return {"tenant_id": tenant_id, "business_id": business_id, "business_name": "Студия", "revision": 0}


@pytest.fixture
def client(monkeypatch):
    events = Events()
    registry = OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
    monkeypatch.setattr(routes, "CTALandingIntakeService", Intake)
    monkeypatch.setattr(routes, "business_owner_scope",
                        lambda **_: (SimpleNamespace(actor_id="owner-1"), "t1", "b1"))
    router = APIRouter()
    routes.register_public_site_routes(router=router, enforce_public_security=lambda **_: None,
                                       organization_registry=registry, workspace_event_store=events)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), registry, events


def test_flag_off_keeps_the_old_settings_contract(client, monkeypatch):
    http, _, _ = client
    monkeypatch.delenv("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", raising=False)
    assert "organization" not in http.get("/business-workspace/settings").json()
    assert http.post("/business-workspace/organization", json={"name": "X"},
                     headers={"X-Idempotency-Key": "k"}).status_code == 404


def test_telegram_card_and_web_settings_are_one_projection(client, monkeypatch):
    http, registry, _ = client
    monkeypatch.setenv("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", "1")
    organization_card(registry=registry, tenant_id="t1", business_id="b1", user_id="tg-admin",
                      operation="organization_create", arg="ООО Студия | услуги", decision_id="d-1")
    view = http.get("/business-workspace/settings").json()
    assert view["business_id"] == "b1" and view["organization"]["organization_id"] == "b1"
    assert view["organization"]["name"] == "ООО Студия"
    assert view["projection_source"] == "application.organization.registry"
    # Web edit goes through the same registry; Telegram reads it back.
    saved = http.post("/business-workspace/organization",
                      json={"name": "ООО Студия Плюс", "organization_type": "услуги",
                            "expected_updated_at_ms": view["organization"]["updated_at_ms"]},
                      headers={"X-Idempotency-Key": "web-1"}).json()
    assert saved["organization"]["name"] == "ООО Студия Плюс"
    text, _ = organization_card(registry=registry, tenant_id="t1", business_id="b1", user_id="tg-admin",
                                operation="organization_show", arg="", decision_id="d-2")
    assert "ООО Студия Плюс" in text
    assert len(registry.list_for_business(tenant_id="t1", business_id="b1")) == 1


def test_stale_web_edit_after_telegram_change_is_rejected(client, monkeypatch):
    http, registry, _ = client
    monkeypatch.setenv("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", "1")
    created = http.post("/business-workspace/organization", json={"name": "Первое"},
                        headers={"X-Idempotency-Key": "web-0"}).json()["organization"]
    assert created["organization_id"] == "b1"  # same business id as Telegram
    organization_card(registry=registry, tenant_id="t1", business_id="b1", user_id="tg-admin",
                      operation="organization_name", arg="Из Telegram", decision_id="d-9")
    stale = http.post("/business-workspace/organization",
                      json={"name": "Из веба", "expected_updated_at_ms": created["updated_at_ms"] - 1},
                      headers={"X-Idempotency-Key": "web-2"})
    assert stale.status_code == 409
    assert registry.get(tenant_id="t1", business_id="b1", organization_id="b1").name == "Из Telegram"
    assert http.post("/business-workspace/organization", json={"name": "x", "inn": "1"},
                     headers={"X-Idempotency-Key": "web-3"}).status_code == 422
    assert http.post("/business-workspace/organization", json={"name": "x"}).status_code == 422


def test_settings_show_the_canonical_owner_parameters(client, monkeypatch):
    http, _, events = client
    monkeypatch.setenv("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", "1")
    events.events.append({"tenant_id": "t1", "event_type": "business_admin@v1", "user_id": "u",
                          "payload": {"step": "setting", "key": "work_hours", "value": "10-19"}})
    view = http.get("/business-workspace/settings").json()
    assert set(view["changed_via"]) == {"operational_settings", "notifications", "permissions", "linked_channels"}
    assert view["notifications"] == [] and view["permissions"]["members"] == 0
