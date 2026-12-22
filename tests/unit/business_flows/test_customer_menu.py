"""Customer navigation is tested through the actual DecisionCore booking owner.

The unconnected donor cpi implementation was never emitted by any provider.
Keep its paging, stale-selection and identity protections on the live bk route.
"""
from functools import partial

from application.business_flows import bookings as bk
from core.policies.telegram.routes.business_flow_routes import booking_callback
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from core.ux.unified_messenger_menu import customer_booking_menu
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.inbound_message import InboundMessage
from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
from tests.unit.telegram_p1a._support import make_ctx

NOW = 1_800_000_000_000


def test_menu_actions_go_to_one_booking_owner():
    ctx = make_ctx(cmd="", text="", args="", product={"product_id": "organization_platform"})
    rows = customer_booking_menu()["inline_keyboard"]
    for row, operation in zip(rows, ("list", "mine", "home"), strict=True):
        act = booking_callback(ctx, "42", row[0]["callback_data"], {}, {})
        assert act.action == "bookings@v1" and act.payload["op"] == operation
    for invalid in ("cpi:book:s1", "cpi:programs:0", "bk:book:s1", "bk:list:-1", "привет", ""):
        assert booking_callback(ctx, "42", invalid, {}, {}) is None


def _visit(flow, command, *, business="b1", user="77", account="900"):
    msg = InboundMessage(tenant_id="t1", user_id=user, channel="vk", text=command,
        transport_message_id="m", metadata={"chat_id": user},
        verified_business_id=business, verified_provider_account_id=account)
    act = UnifiedTelegramPolicyV3().propose(map_inbound_to_world_state(msg))
    assert act.action == "bookings@v1"
    result = handle_bookings({"tenant_id": "t1", **act.payload}, flow.effects, flow.env,
                             event_store=flow.store, now_ms=NOW)
    return result, flow.effects.sent[-1] if result.get("ok") else None


def _buttons(message):
    return [b["callback_data"] for row in message["reply_markup"]["inline_keyboard"] for b in row]


def test_customer_pages_and_booking_use_current_slots(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    _open_business(flow, "b1")
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for day in range(20, 28):
        run(op="add_slot", arg=f"2027-01-{day} 15:00 60 Consultation {day}", business_id="b1")
    _, first = _visit(flow, "bk:list:0")
    assert "Страница 1/2" in first["text"] and "bk:list:1" in _buttons(first)
    assert sum(x.startswith("bk:book:") for x in _buttons(first)) == 6
    _, last = _visit(flow, "bk:list:1")
    assert "Страница 2/2" in last["text"] and "bk:list:0" in _buttons(last)
    assert sum(x.startswith("bk:book:") for x in _buttons(last)) == 2
    _, stale = _visit(flow, "bk:list:5")
    assert "устарела" in stale["text"] and "bk:list:0" in _buttons(stale)
    choice = next(x for x in _buttons(last) if x.startswith("bk:book:"))
    _, booked = _visit(flow, choice)
    assert "Вы записаны" in booked["text"]
    _, replayed = _visit(flow, choice)
    assert "устарела" in replayed["text"]
    facts = [e["payload"] for e in flow.store.events if e["event_type"] == "bookings@v1"]
    assert sum(x.get("step") == "booked" for x in facts) == 1
    assert sum(x.customer_id == "vk:900:77" for x in bk.replay(facts).values()) == 1


def test_customer_button_rejects_foreign_identity_and_missing_verified_scope(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    for business in ("b1", "b2"):
        _open_business(flow, business)
        flow.run(partial(handle_bookings, now_ms=NOW), op="add_slot",
                 arg="2027-01-21 15:00 60 Consultation", business_id=business)
    _, listing = _visit(flow, "bk:list:0")
    choice = next(x for x in _buttons(listing) if x.startswith("bk:book:"))
    for scope in ({"business": "b2"}, {"user": "78"}, {"account": "901"}):
        _, stale = _visit(flow, choice, **scope)
        assert "устарела" in stale["text"]
    blocked, _ = _visit(flow, choice, account="")
    assert not blocked["ok"]
    assert not any(e["payload"].get("step") == "booked" for e in flow.store.events)
