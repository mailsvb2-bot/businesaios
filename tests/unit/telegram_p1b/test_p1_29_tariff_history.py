"""P1-29: tariff change history read model (versions, approvals, authors) in Telegram and web."""

from __future__ import annotations

from core.admin.read_models.pricing import pricing_change_history
from core.policies.telegram.handlers.admin.pricing import handle_pricing
from core.policies.telegram.helpers import ProposedAction
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from tests.unit.telegram_p1a._support import BUSINESS, PRODUCT, TENANT, make_ctx


class Store:
    def __init__(self, events):
        self.events = events

    def iter_events(self, *, tenant_id, event_type=None, end_ms=None, **_):
        return [e for e in self.events if e["tenant_id"] == tenant_id and e["event_type"] == event_type
                and (end_ms is None or e["timestamp_ms"] <= end_ms)]


def _ev(kind, ts, user, **payload):
    base = {"business_id": BUSINESS, "product_id": PRODUCT}
    return {"tenant_id": TENANT, "event_type": f"admin_pricing_change_{kind}", "timestamp_ms": ts, "user_id": user,
            "payload": {**base, **payload}}


EVENTS = [
    _ev("requested", 1, "100", request_id="r1", plan_id=2, new_price=2990, requested_by="100"),
    _ev("applied", 5, "200", request_id="r1", pricing_version="v21", old_price=2490, new_price=2990,
        catalog_revision_after="sha-1", requested_by="100"),
    _ev("requested", 6, "100", request_id="r2", plan_id=2, new_price=1990, requested_by="100"),
    _ev("rejected", 7, "300", request_id="r2", reason="слишком дёшево"),
    _ev("requested", 8, "101", request_id="r3", plan_id=3, new_price=5000, requested_by="101"),
    {**_ev("requested", 9, "9", request_id="foreign", plan_id=2, new_price=1), "payload": {
        "request_id": "foreign", "plan_id": 2, "new_price": 1, "business_id": "other-biz", "product_id": PRODUCT}},
]


def test_history_has_versions_approvals_and_authors():
    rows = pricing_change_history(Store(EVENTS), tenant_id=TENANT, business_id=BUSINESS, now_ms=100)
    by_id = {r["request_id"]: r for r in rows}
    assert set(by_id) == {"r1", "r2", "r3"}  # other business is excluded
    assert by_id["r1"] | {} == {**by_id["r1"], "status": "applied", "version": "v21", "old_price": 2490,
                                 "requested_by": "100", "decided_by": "200", "catalog_revision": "sha-1"}
    assert by_id["r2"]["status"] == "rejected" and by_id["r2"]["decided_by"] == "300"
    assert by_id["r3"]["status"] == "pending" and by_id["r3"]["decided_by"] == ""
    assert [r["request_id"] for r in rows] == ["r3", "r2", "r1"]


def test_telegram_button_shows_history_instead_of_events_sqlite():
    rows = pricing_change_history(Store(EVENTS), tenant_id=TENANT, now_ms=100)
    pm = lambda **kw: ProposedAction(action="send_message@v1", payload=kw)  # noqa: E731
    out = handle_pricing(make_ctx(callback_data="admin:tariffs:history", is_admin=True,
                                  admin_metrics={"pricing_history": rows}), pm=pm)
    text = out.payload["text"]
    assert "events.sqlite" not in text and "2490 → 2990 ₽" in text and "версия: v21" in text and "решение: 300" in text
    denied = handle_pricing(make_ctx(callback_data="admin:tariffs:history"), pm=pm)
    assert "Доступ запрещён" in denied.payload["text"]


def test_web_view_is_business_scoped():
    view = ProviderAdminRouteHandlers(customer_event_store=Store(EVENTS)).get_tariff_history(tenant_id=TENANT, business_id=BUSINESS)
    assert {r["request_id"] for r in view["changes"]} == {"r1", "r2", "r3"}
