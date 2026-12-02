"""P3-45: the event page asks for reminder consent; the contact is stored only with an explicit, versioned,
revocable consent that has retention. Reminders go out only through /actions/execute -> approval -> executor."""
from __future__ import annotations

from pathlib import Path

import pytest

from application.public_site import event_landing_registry as module
from application.public_site.event_landing_registry import REMINDER_CONSENT_VERSION, EventLandingRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault
from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content

T, B, E = "tenant-a", "business-a", "event-1"
ROOT = Path(__file__).resolve().parents[3]


def _registry(monkeypatch, *, enabled=True):
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", "p3-45-pepper-0123456789abcdef")
    monkeypatch.setenv("BAI_EVENT_REGISTRATION_LINKS_ENABLED", "1")
    if enabled:
        monkeypatch.setenv("BAI_EVENT_REMINDER_CONSENT_ENABLED", "1")
    else:
        monkeypatch.delenv("BAI_EVENT_REMINDER_CONSENT_ENABLED", raising=False)
    vault = InMemorySecretVault()
    registry = EventLandingRegistry(event_store=MemoryEventStore(), idempotency_store=InMemoryIdempotencyStore(), pii_vault=vault)
    registry.create(tenant_id=T, business_id=B, event_id=E, content=_content("Вебинар"), source="manual", idempotency_key="c1", actor_id="owner")
    registry.transition(tenant_id=T, business_id=B, event_id=E, action="publish", expected_revision=1, idempotency_key="p1", actor_id="owner")
    return registry, vault


def _active(vault):
    return [r for r in vault.list_records() if r.is_active()]


def test_without_consent_only_the_fingerprint_is_kept(monkeypatch):
    registry, vault = _registry(monkeypatch)
    receipt = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1")
    assert receipt["reminder_contact_stored"] is False and vault.list_records() == ()
    (row,) = registry.registration_links(tenant_id=T, business_id=B, event_id=E)
    assert row["reminders"]["allowed"] is False and row["reminders"]["reason"] == "contact_not_stored"
    with pytest.raises(PermissionError, match="not_given"):
        registry.reminder_plan(tenant_id=T, business_id=B, event_id=E, registration_id=receipt["registration_id"])


def test_flag_off_never_stores_the_contact_even_with_consent(monkeypatch):
    registry, vault = _registry(monkeypatch, enabled=False)
    receipt = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1",
                                reminder_consent=True, reminder_consent_version=REMINDER_CONSENT_VERSION)
    assert receipt["reminder_contact_stored"] is False and vault.list_records() == ()


def test_consent_stores_contact_and_gives_an_approval_bound_plan_then_revocation_erases(monkeypatch):
    registry, vault = _registry(monkeypatch)
    with pytest.raises(ValueError, match="outdated"):
        registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r0",
                          reminder_consent=True, reminder_consent_version="old")
    receipt = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1",
                                reminder_consent=True, reminder_consent_version=REMINDER_CONSENT_VERSION)
    rid = receipt["registration_id"]
    assert receipt["reminder_contact_stored"] is True and len(_active(vault)) == 1
    consent = registry.reminder_consent(tenant_id=T, business_id=B, registration_id=rid)
    assert consent["consent_version"] == REMINDER_CONSENT_VERSION and consent["retention_until_ms"] > consent["granted_at_ms"]
    (row,) = registry.registration_links(tenant_id=T, business_id=B, event_id=E)
    assert row["reminders"]["allowed"] is True and "a@example.ru" not in str(row)
    plan = registry.reminder_plan(tenant_id=T, business_id=B, event_id=E, registration_id=rid)
    assert plan["recipient"] == "a@example.ru" and plan["action_type"] == "send_message@v1"
    assert plan["execution_allowed"] is False and plan["next_boundary"] == "/actions/execute"
    # Participant withdraws by e-mail: the contact is erased and reminders stop.
    found = registry.registration_for_email(tenant_id=T, business_id=B, event_id=E, email=" A@example.ru")
    registry.revoke_reminder_consent(tenant_id=T, business_id=B, event_id=E, registration_id=found, by="participant")
    assert _active(vault) == []
    assert registry.registration_links(tenant_id=T, business_id=B, event_id=E)[0]["reminders"]["reason"] == "consent_revoked"
    with pytest.raises(PermissionError, match="revoked"):
        registry.reminder_plan(tenant_id=T, business_id=B, event_id=E, registration_id=rid)
    # A fresh explicit consent can be given again.
    again = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r2",
                              reminder_consent=True, reminder_consent_version=REMINDER_CONSENT_VERSION)
    assert again["reminder_contact_stored"] is True and len(_active(vault)) == 1


def test_retention_expiry_purges_the_contact(monkeypatch):
    registry, vault = _registry(monkeypatch)
    rid = registry.register(tenant_id=T, business_id=B, event_id=E, email="a@example.ru", consent=True, idempotency_key="r1",
                            reminder_consent=True, reminder_consent_version=REMINDER_CONSENT_VERSION)["registration_id"]
    until = registry.reminder_consent(tenant_id=T, business_id=B, registration_id=rid)["retention_until_ms"]
    monkeypatch.setattr(registry, "_now", lambda: until + 1)
    with pytest.raises(PermissionError, match="expired"):
        registry.reminder_plan(tenant_id=T, business_id=B, event_id=E, registration_id=rid)
    assert _active(vault) == []
    assert registry.reminder_consent(tenant_id=T, business_id=B, registration_id=rid)["status"] == "revoked"


def test_routes_and_ui_ask_for_consent_and_send_via_approvals():
    public = (ROOT / "adapters/api/fastapi/public_site_routes.py").read_text(encoding="utf-8")
    owner = (ROOT / "adapters/api/fastapi/business_workspace_event_landing_routes.py").read_text(encoding="utf-8")
    assert "reminder_consent_version" in public and "/reminder-consent/revoke" in public
    assert "/reminder-plan" in owner and "/reminder-consent/revoke" in owner
    page = (ROOT / "frontend/src/PublicEventLanding.jsx").read_text(encoding="utf-8")
    assert "reminder_consent" in page and "reminder_consent_version" in page
    ui = (ROOT / "frontend/src/EventLandingWorkspace.jsx").read_text(encoding="utf-8")
    assert "/reminder-plan" in ui and "/actions/execute" in ui and "send_message@v1" in ui
    assert module.REMINDER_CONSENT_TEXT and "отозвать" in module.REMINDER_CONSENT_TEXT
