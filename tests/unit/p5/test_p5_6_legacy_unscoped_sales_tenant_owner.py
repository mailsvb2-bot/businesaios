"""P5-6 (rebased on main): main's executor op sales_pipeline@v1 legacy_attribute claims a quarantined
pre-D2 lead for the selected business. With business role bindings on, only a tenant owner (platform admin,
tenant-wide owner/admin grant, or the pre-RBAC owner identity) may run it; business-bound staff cannot pull
another business's history into theirs. Main's owner route keeps showing only the count (no lead ids)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.admin.roles_read_model import is_tenant_owner, tenant_owner
from runtime.handler_impl.domains import business_flow_ops as ops
from tests.unit.p5.test_p5_5_business_role_bindings import Effects, _grant, _store

ENV = SimpleNamespace(decision=SimpleNamespace(decision_id="d-6", correlation_id="c-6"))


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setenv("BAI_SALES_LEGACY_QUARANTINE_ENABLED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    for name in ("ADMIN_USER_IDS", "ADMIN_IDS", "BAI_SALES_BUSINESS_SCOPE_REQUIRED"):
        monkeypatch.delenv(name, raising=False)


def _world():
    store = _store("b1", "b2")
    store.append({"tenant_id": "t", "event_type": "sales_pipeline@v1", "type": "sales_pipeline@v1", "timestamp_ms": 3,
                  "payload": {"tenant_id": "t", "step": "lead_added", "lead_id": "L-orphan", "name": "Old"}})
    return store


def _claim(store, user="100"):
    fx = Effects()
    ops.handle_sales_pipeline({"tenant_id": "t", "user_id": user, "business_id": "b1", "op": "legacy_attribute",
                               "arg": "claim:L-orphan"}, fx, ENV, event_store=store)
    return fx


def _attributed(fx):
    return [s for s in fx.sent if "привязан к выбранному бизнесу" in s.get("text", "")]


def test_business_bound_staff_cannot_claim_legacy_leads():
    store = _world()
    _grant(store, "100", "operator", "b1")
    fx = _claim(store)
    assert "только владелец аккаунта" in fx.sent[0]["text"] and not _attributed(fx)
    assert tenant_owner(store, tenant_id="t", user_id="100") is False


def test_tenant_owner_and_pre_rbac_owner_may_claim(monkeypatch):
    store = _world()
    assert tenant_owner(store, tenant_id="t", user_id="100") is True  # no grants at all: pre-RBAC owner identity
    _grant(store, "100", "operator", "b1")
    _grant(store, "100", "owner", ts=11)  # tenant-wide owner grant restores access
    assert tenant_owner(store, tenant_id="t", user_id="100") is True
    assert "Лид привязан к выбранному бизнесу" in _claim(store).sent[0]["text"]
    _grant(store, "300", "marketer", "b2")
    monkeypatch.setenv("ADMIN_USER_IDS", "300")
    assert tenant_owner(store, tenant_id="t", user_id="300") is True


def test_flag_off_is_unchanged(monkeypatch):
    store = _world()
    _grant(store, "100", "operator", "b1")
    monkeypatch.delenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED")
    assert is_tenant_owner(store, tenant_id="t", user_id="100", is_platform_admin=False) is True
    assert "только владелец" not in _claim(store).sent[0]["text"]
