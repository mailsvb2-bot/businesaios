"""P5-4: public/owner pages (CTA status, owner business list, session display name) read the business
name from OrganizationRegistry; the onboarding snapshot is only a read-only fallback, never written."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.public_site_routes as routes
from application.organization import OrganizationRegistry
from application.public_site.cta_intake import CTALandingIntakeService
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.business_catalog_ops import organization_card
from tests.unit.telegram_p1b.test_p1_25_26_unified_settings import Events


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED", "1")
    monkeypatch.setenv("BAI_ORGANIZATION_NAME_CANONICAL_ENABLED", "1")
    intake = CTALandingIntakeService(storage_path=str(tmp_path / "intake.jsonl"))
    lead = intake.submit(payload={"business_name": "Студия", "industry": "services"}, owner_account_id="owner-one")
    events = Events()
    registry = OrganizationRegistry(event_store=events, idempotency_store=InMemoryIdempotencyStore())
    monkeypatch.setattr(routes, "CTALandingIntakeService", lambda *a, **k: intake)
    monkeypatch.setattr(routes, "business_owner_scope",
                        lambda **_: (SimpleNamespace(actor_id="owner-1"), lead.tenant_id, lead.business_id))
    router = APIRouter()
    routes.register_public_site_routes(router=router, enforce_public_security=lambda **_: None,
                                       organization_registry=registry, workspace_event_store=events)
    app = FastAPI()
    app.include_router(router)
    return SimpleNamespace(http=TestClient(app), intake=intake, registry=registry, events=events,
                           tenant=lead.tenant_id, business=lead.business_id)


def _rename(e, name):
    organization_card(registry=e.registry, tenant_id=e.tenant, business_id=e.business, user_id="tg",
                      operation="organization_create", arg=f"{name} | услуги", decision_id="d-p5-4")


def _status(e):
    intake_id = e.intake.list_owner_businesses(owner_account_id="owner-one")[0]["intake_id"]
    return e.http.get(f"/public-site/cta/{intake_id}").json()


def test_cta_status_page_shows_registry_name(env):
    facts = len(env.events.events)
    before = _status(env)["business_profile"]
    assert before["name"] == "Студия" and before["name_source"] == "cta_intake"  # no org yet: read-only fallback
    assert facts == len(env.events.events)  # reading a public page never writes
    _rename(env, "ООО Студия")
    after = _status(env)["business_profile"]
    assert after["name"] == "ООО Студия" and after["name_source"] == "application.organization.registry"
    assert env.intake.read_business_settings(tenant_id=env.tenant, business_id=env.business)["business_name"] == "Студия"


def test_owner_business_list_and_display_name_use_registry(env):
    _rename(env, "Йога Центр")
    rows = list(env.intake.list_owner_businesses(owner_account_id="owner-one"))
    named = routes._org_named(env.registry, {"ok": True, "businesses": rows})["businesses"]
    assert [r["name"] for r in named] == ["Йога Центр"] and named[0]["name_source"] == "application.organization.registry"
    value = SimpleNamespace(tenant_id=env.tenant, business_id=env.business, business_profile={"name": "Студия"})
    assert routes._display_name(value, env.registry) == "Йога Центр"


def test_flag_off_keeps_onboarding_names(env, monkeypatch):
    _rename(env, "ООО Студия")
    monkeypatch.delenv("BAI_ORGANIZATION_NAME_CANONICAL_ENABLED", raising=False)
    profile = _status(env)["business_profile"]
    assert profile["name"] == "Студия" and "name_source" not in profile
