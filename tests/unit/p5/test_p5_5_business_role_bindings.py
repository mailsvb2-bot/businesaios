"""P5-5: membership without a second registry — admin_set_role@v1 carries an optional business_id
(business-scoped role binding in admin_role_set); the P4-6 sales gate uses it so staff of one business
cannot work in another; tenant owners (platform admin, tenant-wide owner/admin) keep full access."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from application.organization.registry import OrganizationRegistry
from core.admin.roles_read_model import allowed_businesses, roles_for_user, team_roles_snapshot
from core.policies.telegram.handlers.admin.roles_perms import handle_roles_perms
from core.policies.telegram.helpers import propose_message
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime._internal.effects_domains.admin_state_support import emit_toggle_event
from runtime.handler_impl.domains import admin_ops
from runtime.handler_impl.domains import business_flow_ops as ops
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tests.unit.telegram_p1a._support import make_ctx

ENV = SimpleNamespace(decision=SimpleNamespace(decision_id="d-1", correlation_id="c-1"))


class Effects:
    def __init__(self, store=None):
        self.store = store
        self.sent, self.settings, self.tracked = [], [], []

    def send_message(self, **kw):
        self.sent.append(kw)
        return {"ok": True, "message_id": len(self.sent), "evidence": {"source": "test_router"}}

    def set_user_setting(self, **kw):
        self.settings.append(kw)

    def track_event(self, **kw):
        self.tracked.append(kw)
        if self.store is not None:
            self.store.append({"tenant_id": kw["payload"]["tenant_id"], **kw})
        return {"ok": True}


def _fact(store, ts, **payload):
    store.append({"tenant_id": "t", "event_type": "sales_pipeline@v1", "type": "sales_pipeline@v1", "timestamp_ms": ts,
                  "payload": {"tenant_id": "t", **payload}})


def _store(*businesses):
    store = MemoryEventStore()
    orgs = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
    for b in businesses:
        orgs.create(tenant_id="t", business_id=b, organization_id=b, idempotency_key=f"org-{b}", name=f"Studio {b}")
    _fact(store, 1, step="lead_added", lead_id="lead_aaaaaaaaaaaaaaaa", name="Anna", source="web", business_id="b1")
    _fact(store, 2, step="lead_added", lead_id="lead_bbbbbbbbbbbbbbbb", name="Boris", source="web", business_id="b2")
    return store


def _run(store, op="list", arg="", **extra):
    fx = Effects()
    body = {"tenant_id": "t", "user_id": "100", "op": op, "arg": arg, **extra}
    out = ops.handle_sales_pipeline(body, fx, ENV, event_store=store)
    return out, fx


def _buttons(fx):
    return [b["callback_data"] for row in fx.sent[0]["reply_markup"]["inline_keyboard"] for b in row]

FLAG = "BAI_BUSINESS_ROLE_BINDINGS_ENABLED"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    monkeypatch.delenv("ADMIN_IDS", raising=False)


def _grant(store, user, role, business="", enabled=True, ts=10):
    payload = {"tenant_id": "t", "target_user_id": user, "role": role, "enabled": enabled, **({"business_id": business} if business else {})}
    store.append({"tenant_id": "t", "event_type": "admin_role_set", "type": "admin_role_set", "timestamp_ms": ts, "payload": payload})


class Log:
    def __init__(self):
        self.events = []

    def emit(self, **kw):
        self.events.append(kw)


def test_effect_records_the_binding_in_the_one_rbac_event():
    log = Log()
    payload = emit_toggle_event(log, event_type="admin_role_set", decision_id="d", correlation_id="c", tenant_id="t", admin_id="1",
                                target_user_id="200", field_name="role", field_value="operator", enabled=True, business_id="b1")
    assert payload["business_id"] == "b1" and log.events[0]["event_type"] == "admin_role_set"
    plain = emit_toggle_event(log, event_type="admin_role_set", decision_id="d", correlation_id="c", tenant_id="t", admin_id="1",
                              target_user_id="200", field_name="role", field_value="operator", enabled=True)
    assert "business_id" not in plain  # tenant-wide grant: pre-P5 contract unchanged


def test_handler_validates_the_business_against_active_organizations(monkeypatch):
    calls = []
    fx = SimpleNamespace(admin_set_role=lambda **kw: calls.append(kw) or {"ok": True, "status": "verified"})
    store, base = _store("b1", "b2"), {"tenant_id": "t", "admin_id": "1", "target_user_id": "200", "enabled": True}
    assert admin_ops.handle_admin_set_role({**base, "role": "operator", "business_id": "b9"}, fx, ENV, event_store=store)["reason"] == "business_not_active_organization"
    assert admin_ops.handle_admin_set_role({**base, "role": "admin", "business_id": "b1"}, fx, ENV, event_store=store)["reason"] == "admin_role_is_tenant_wide"
    assert not calls
    assert admin_ops.handle_admin_set_role({**base, "role": "operator", "business_id": "b1"}, fx, ENV, event_store=store)["ok"]
    assert calls[-1]["business_id"] == "b1"
    admin_ops.handle_admin_set_role({**base, "role": "operator"}, fx, ENV, event_store=store)
    assert "business_id" not in calls[-1]
    monkeypatch.delenv(FLAG)
    assert admin_ops.handle_admin_set_role({**base, "role": "operator", "business_id": "b1"}, fx, ENV, event_store=store)["reason"] == "business_role_bindings_disabled"


def test_bound_staff_cannot_reach_another_business():
    # main's sales gate (BAI_SALES_BUSINESS_SCOPE_REQUIRED) offers only the actor's member businesses
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1")
    _, fx = _run(store, business_id="b2")
    assert "Boris" not in fx.sent[0]["text"] and _buttons(fx) == ["sales:biz:b1"] and not fx.tracked
    _, fx = _run(store, "business_select", "b2")
    assert "недоступен" in fx.sent[0]["text"] and not fx.settings
    _, fx = _run(store)  # the only allowed business is used automatically
    assert "Anna" in fx.sent[-1]["text"] and "Boris" not in fx.sent[-1]["text"]


def test_tenant_owner_and_platform_admin_keep_full_access(monkeypatch):
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1")
    _grant(store, "100", "owner")  # tenant-wide owner
    active = {"b1": "Studio b1", "b2": "Studio b2"}
    assert allowed_businesses(store, tenant_id="t", user_id="100", is_platform_admin=False, active=active) == active
    _grant(store, "300", "marketer", "b2")
    assert allowed_businesses(store, tenant_id="t", user_id="300", is_platform_admin=True, active=active) == active
    monkeypatch.setenv("ADMIN_USER_IDS", "300")
    _, fx = _run(store, business_id="b1", user_id="300")
    assert "Anna" in fx.sent[-1]["text"]


def test_scopes_do_not_overwrite_each_other_and_flag_off_is_unchanged(monkeypatch):
    store = _store("b1", "b2")
    _grant(store, "200", "operator", "b1", ts=10)
    _grant(store, "200", "operator", "b2", ts=11)
    _grant(store, "200", "operator", "b2", enabled=False, ts=12)
    assert roles_for_user(store, tenant_id="t", user_id="200") == {"operator"}
    assert team_roles_snapshot(store, tenant_id="t")["200"] == ["operator"]
    active = {"b1": "Studio b1", "b2": "Studio b2"}
    assert allowed_businesses(store, tenant_id="t", user_id="200", is_platform_admin=False, active=active) == {"b1": "Studio b1"}
    monkeypatch.delenv(FLAG)
    assert allowed_businesses(store, tenant_id="t", user_id="200", is_platform_admin=False, active=active) == active


def test_telegram_command_proposes_the_binding_through_the_executor():
    def pm(*, text, reply_markup=None):
        return propose_message(user_id="1", text=text, reply_markup=reply_markup)
    got = handle_roles_perms(make_ctx(cmd="/role_add", args="555 Operator b1", is_admin=True), user_id="1", pm=pm)
    assert got.action == "admin_set_role@v1" and got.payload["role"] == "operator" and got.payload["business_id"] == "b1"
    plain = handle_roles_perms(make_ctx(cmd="/role_add", args="555 operator", is_admin=True), user_id="1", pm=pm)
    assert "business_id" not in plain.payload


def test_revoking_last_grant_never_restores_legacy_owner_access():
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1", ts=10)
    _, authorized = _run(store, business_id="b1")
    assert "Anna" in authorized.sent[-1]["text"]
    _grant(store, "100", "operator", "b1", enabled=False, ts=11)
    assert allowed_businesses(store, tenant_id="t", user_id="100", is_platform_admin=False,
                              active={"b1":"Studio b1","b2":"Studio b2"}) == {}
    _, denied = _run(store, business_id="b1")
    assert "Anna" not in denied.sent[-1]["text"] and "Boris" not in denied.sent[-1]["text"]
    _, denied = _run(store, "business_select", "b2")
    assert not denied.settings and not denied.tracked
    _grant(store, "100", "operator", "b2", ts=12)
    _, restored = _run(store, business_id="b2")
    assert "Boris" in restored.sent[-1]["text"] and "Anna" not in restored.sent[-1]["text"]


def test_business_roles_never_leak_privileges_across_businesses():
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1", ts=10)
    _grant(store, "100", "owner", "b2", ts=11)
    assert not ops._actor_permits({"user_id":"100","business_id":"b1"},event_store=store,
                                  tenant_id="t",permission="payments")
    assert ops._actor_permits({"user_id":"100","business_id":"b2"},event_store=store,
                              tenant_id="t",permission="payments")
    assert not ops._actor_permits({"user_id":"100"},event_store=store,tenant_id="t",permission="payments")


def test_scoped_owner_cannot_publish_across_business_or_revive_cached_draft_action():
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1", ts=10)
    _grant(store, "100", "owner", "b2", ts=11)

    def draft(business, *, persisted=True):
        fx = Effects(store if persisted else None)
        out = ops.handle_business_admin({"tenant_id":"t","user_id":"100","business_id":business,
            "op":"post_add","arg":"vk Событие | описание"},fx,ENV,event_store=store)
        return out, fx

    denied, fx = draft("b1")
    assert denied["reason"] == "publication_business_access_denied" and not fx.sent and not fx.tracked
    _, lost = draft("b2", persisted=False)
    assert "Изменение не подтверждено" in lost.sent[-1]["text"]
    assert len(lost.tracked) == 1 and not lost.sent[-1].get("track_event_type")
    _, authorized = draft("b2")
    assert len(authorized.tracked) == 1 and authorized.tracked[0]["payload"]["business_id"] == "b2"
    assert not authorized.sent[-1].get("track_event_type")
    assert "Не получилось" not in authorized.sent[-1]["text"]
    assert any(e.get("event_type") == "business_admin@v1" and e["payload"]["business_id"] == "b2" for e in store)
    _grant(store, "100", "owner", "b2", enabled=False, ts=12)
    replay, fx = draft("b2")
    assert replay["reason"] == "publication_business_access_denied" and not fx.sent and not fx.tracked


def test_signed_business_scope_cannot_be_overwritten_by_body():
    from runtime.execution.context import execution_business_scope

    store = _store("b1", "b2")
    _grant(store, "100", "owner", "b1")
    with execution_business_scope("b2"):
        assert not ops._actor_permits({"user_id":"100","business_id":"b1"},event_store=store,
                                      tenant_id="t",permission="payments")


def test_visual_studio_selects_single_authorized_business_without_borrowing_role():
    store = _store("b1", "b2")
    _grant(store, "100", "operator", "b1", ts=10)
    _grant(store, "100", "owner", "b2", ts=11)

    def studio(business=""):
        fx = Effects()
        ops.handle_event_series({"tenant_id":"t","user_id":"100","business_id":business,
            "op":"studio","arg":""},fx,ENV,event_store=store)
        return fx

    denied=studio("b1")
    assert "Недостаточно прав" in denied.sent[-1]["text"] and not denied.tracked
    accepted=studio("b2")
    assert "Недостаточно прав" not in accepted.sent[-1]["text"]
    _grant(store,"100","operator","b1",enabled=False,ts=12)
    selected=studio()
    assert "Недостаточно прав" not in selected.sent[-1]["text"] and "Выберите доступный бизнес" not in selected.sent[-1]["text"]
