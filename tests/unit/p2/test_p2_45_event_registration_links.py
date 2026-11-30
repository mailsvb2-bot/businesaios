"""P2-45: event registrations linked to canonical inquiries, payments, reminders and attendance."""
from __future__ import annotations

from pathlib import Path

import pytest

from application.lead.registry import LeadRegistry
from application.public_site.event_landing_registry import EventLandingRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content

T, B, E = "tenant-a", "business-a", "event-1"


def _published(monkeypatch, *, linked: bool):
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", "p2-45-pepper-0123456789abcdef")
    if linked:
        monkeypatch.setenv("BAI_EVENT_REGISTRATION_LINKS_ENABLED", "1")
    else:
        monkeypatch.delenv("BAI_EVENT_REGISTRATION_LINKS_ENABLED", raising=False)
    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    leads = LeadRegistry(event_store=events, idempotency_store=claims)
    registry = EventLandingRegistry(event_store=events, idempotency_store=claims, lead_registry=leads)
    registry.create(tenant_id=T, business_id=B, event_id=E, content=_content("Вебинар"), source="manual", idempotency_key="c1", actor_id="owner")
    registry.transition(tenant_id=T, business_id=B, event_id=E, action="publish", expected_revision=1, idempotency_key="p1", actor_id="owner")
    return registry, leads


def test_flag_off_keeps_the_old_registration_and_refuses_attendance(monkeypatch):
    registry, leads = _published(monkeypatch, linked=False)
    receipt = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1")
    assert receipt["status"] == "received" and leads.list_for_business(tenant_id=T, business_id=B) == ()
    with pytest.raises(PermissionError):
        registry.record_attendance(tenant_id=T, business_id=B, event_id=E, registration_id=receipt["registration_id"],
                                   outcome="attended", idempotency_key="a1", actor_id="owner")


def test_registration_opens_one_canonical_inquiry_and_owner_records_attendance(monkeypatch):
    registry, leads = _published(monkeypatch, linked=True)
    first = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1")
    again = registry.register(tenant_id=T, business_id=B, event_id=E, email="A@example.ru ", consent=True, idempotency_key="r2")
    assert first["registration_id"] == again["registration_id"]
    (lead,) = leads.list_for_business(tenant_id=T, business_id=B)
    assert lead.source == "event_registration"
    (row,) = registry.registration_links(tenant_id=T, business_id=B, event_id=E)
    assert row["inquiry"] == {"lead_id": lead.lead_id, "status": "linked"}
    assert row["payment"] == {"status": "not_requested"}  # events have no price contract in main
    assert row["reminders"]["allowed"] is False and row["reminders"]["reason"] == "contact_not_stored"
    assert row["attendance"]["outcome"] == "unknown"
    assert "email_fingerprint" not in str(row)  # the owner view never exposes contact evidence
    registry.record_attendance(tenant_id=T, business_id=B, event_id=E, registration_id=row["registration_id"],
                               outcome="attended", idempotency_key="a1", actor_id="owner")
    assert registry.registration_links(tenant_id=T, business_id=B, event_id=E)[0]["attendance"] == {"outcome": "attended", "source": "owner_asserted"}
    with pytest.raises(RuntimeError, match="already_recorded"):
        registry.record_attendance(tenant_id=T, business_id=B, event_id=E, registration_id=row["registration_id"],
                                   outcome="no_show", idempotency_key="a2", actor_id="owner")
    with pytest.raises(KeyError):
        registry.record_attendance(tenant_id=T, business_id=B, event_id=E, registration_id="registration:unknown",
                                   outcome="attended", idempotency_key="a3", actor_id="owner")
    # The landing lifecycle itself is untouched by the new facts.
    assert registry.get(tenant_id=T, business_id=B, event_id=E).is_published


def test_workspace_ui_shows_links_behind_flag():
    ui = (Path(__file__).resolve().parents[3] / "frontend" / "src" / "EventLandingWorkspace.jsx").read_text(encoding="utf-8")
    assert "VITE_BAI_EVENT_REGISTRATION_LINKS" in ui and "/registrations/links" in ui and "/attendance" in ui
