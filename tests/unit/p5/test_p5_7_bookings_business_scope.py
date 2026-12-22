"""P5-7: bookings@v1 runs in one trusted business like sales (P4-6): owner ops use verified ingress or the
executor-stored selection after the member access check (P5-5); customer ops use verified ingress (or the
tenant's single business); legacy unscoped bookings are quarantined; ambiguous -> ask to pick."""
from __future__ import annotations

import pytest

from core.policies.telegram.routes import business_flow_routes as routes
from runtime.handler_impl.domains import business_flow_ops as ops
from tests.unit.p5.test_p5_5_business_role_bindings import ENV, Effects, _store
from tests.unit.p5.test_p5_5_business_role_bindings import _grant
from tests.unit.telegram_p1a._support import make_ctx

NOW, DAY = 1_800_000_000_000, 86_400_000


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    for name in ("ADMIN_USER_IDS", "ADMIN_IDS"):
        monkeypatch.delenv(name, raising=False)


def _slot(store, sid, title, business=""):
    payload = {"tenant_id": "t", "step": "slot_opened", "slot_id": sid, "title": title, "starts_at_ms": NOW + DAY, "duration_min": 60,
               **({"business_id": business} if business else {})}
    store.append({"tenant_id": "t", "event_type": "bookings@v1", "type": "bookings@v1", "timestamp_ms": 5, "payload": payload})


def _world(*businesses):
    store = _store(*businesses)
    _slot(store, "s1", "Йога b1", "b1")
    _slot(store, "s2", "Пилатес b2", "b2")
    _slot(store, "s0", "Старый слот")  # pre-P5, no business
    return store


class BookingEffects(Effects):
    """Model the executor's acknowledged append before messenger delivery."""

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.sequence = []

    def track_event(self, **kw):
        super().track_event(**kw)
        payload = kw["payload"]
        self.store.append({"tenant_id": payload["tenant_id"], "event_type": kw["event_type"],
                           "type": kw["event_type"], "timestamp_ms": NOW, "payload": payload})
        self.sequence.append("stored")
        return {"ok": True}

    def send_message(self, **kw):
        self.sequence.append("sent")
        return super().send_message(**kw)


def _run(store, op="list", arg="", user="100", **extra):
    fx = BookingEffects(store)
    out = ops.handle_bookings({"tenant_id": "t", "user_id": user, "op": op, "arg": arg, **extra}, fx, ENV, event_store=store, now_ms=NOW)
    return out, fx


def test_owner_sees_only_the_trusted_business_and_legacy_is_quarantined():
    store = _world("b1", "b2")
    _, fx = _run(store, "home_owner", business_id="b1")
    text = fx.sent[-1]["text"]
    assert "карантине: 1" in text  # the tenant owner (no staff grants) sees the legacy count only
    _, fx = _run(store, "list", business_id="b1", user="555")
    listed = fx.sent[-1]["text"]
    assert "Йога b1" in listed and "Пилатес b2" not in listed and "Старый слот" not in listed


def test_ambiguous_owner_scope_asks_to_pick_and_single_business_is_selected():
    out, fx = _run(_world("b1", "b2"), "home_owner")
    assert out["reason"] == "business_selection_required" and "Записи" in fx.sent[0]["text"]
    assert [b["callback_data"] for row in fx.sent[0]["reply_markup"]["inline_keyboard"] for b in row] == ["sales:biz:b1", "sales:biz:b2"]
    _, fx = _run(_world("b1"), "home_owner")
    assert fx.settings[0]["key"] == "sales:business" and fx.settings[0]["value"] == {"business_id": "b1"}


def test_bound_staff_cannot_open_another_business_and_does_not_see_quarantine():
    store = _world("b1", "b2")
    _grant(store, "100", "operator", "b1")
    out, fx = _run(store, "home_owner", business_id="b2")
    assert out["reason"] == "business_not_allowed" and "Пилатес" not in fx.sent[0]["text"]
    _, fx = _run(store, "home_owner", business_id="b1")
    assert "карантине" not in fx.sent[-1]["text"]


def test_customer_ops_use_verified_ingress_and_record_the_business():
    store = _world("b1", "b2")
    out, fx = _run(store, "list", user="555")
    assert out["reason"] == "business_selection_required" and "reply_markup" not in {k for k, v in fx.sent[0].items() if v}
    _, fx = _run(store, "book", "1", user="555", business_id="b2")
    assert fx.sequence == ["stored", "sent"]
    assert fx.tracked[-1]["event_type"] == "bookings@v1" and fx.tracked[-1]["payload"]["business_id"] == "b2"
    assert fx.tracked[-1]["payload"]["slot_id"] == "s2"
    assert "Вы записаны" in fx.sent[-1]["text"]
    # A second customer cannot acquire the now occupied slot.
    _, again = _run(store, "book", "1", user="556", business_id="b2")
    assert not again.tracked and "Вы записаны" not in again.sent[-1]["text"]
    assert _run(store, "list", user="555", business_id="b9")[0]["reason"] == "business_not_allowed"


def test_flag_off_keeps_the_tenant_wide_schedule(monkeypatch):
    monkeypatch.delenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED")
    _, fx = _run(_world("b1", "b2"), "list", user="555")
    text = fx.sent[-1]["text"]
    assert "Йога b1" in text and "Пилатес b2" in text and "Старый слот" in text


def test_policy_scope_owner_selection_vs_customer_ingress(monkeypatch):
    monkeypatch.setattr(routes, "has_permission", lambda ctx, perm: True)
    unscoped = {"product_id": "organization_platform"}
    stored = {"sales:business": {"business_id": "b2"}}
    owner = routes.handle_business_flow_routes(make_ctx(cmd="/add_slot", text="/add_slot x", args="x", product=unscoped, settings=stored), user_id="100")
    assert owner.action == "bookings@v1" and owner.payload["business_id"] == "b2"
    customer = routes.handle_business_flow_routes(make_ctx(cmd="/book", text="/book 1", args="1", product=unscoped, settings=stored), user_id="555")
    assert customer.action == "bookings@v1" and "business_id" not in customer.payload  # never the stored owner selection


def test_revoked_staff_cannot_use_previously_open_booking_menu():
    store = _world("b1", "b2")
    _grant(store, "100", "operator", "b1", ts=10)
    _, before = _run(store, "home_owner", business_id="b1")
    assert before.sent
    _grant(store, "100", "operator", "b1", enabled=False, ts=11)
    out, after = _run(store, "home_owner", business_id="b1")
    assert out["ok"] is False
    assert "Йога" not in after.sent[-1]["text"] and "Пилатес" not in after.sent[-1]["text"]
    assert not after.settings and not after.tracked
    # Public users can still book in a verified business; revoking staff
    # access must not remove the ordinary customer route.
    _, customer = _run(store, "book", "1", user="100", business_id="b1")
    assert customer.sequence == ["stored", "sent"]
    assert customer.tracked[-1]["payload"]["slot_id"] == "s1"
    assert "Вы записаны" in customer.sent[-1]["text"]
