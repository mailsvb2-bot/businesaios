from __future__ import annotations

from functools import partial

import pytest

from application.business_flows import cockpit as cp
from application.business_flows import customer_timeline as ct
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_business_ops_summary

NOW = 1_800_000_000_000
LATER = NOW + 30 * 86_400_000


def _screen(flow, data, now=LATER):
    flow.run(partial(handle_business_ops_summary, now_ms=now), op="cockpit", arg=data)
    msg = flow.effects.sent[-1]
    return msg["text"], [b["callback_data"] for r in (msg.get("reply_markup") or {}).get("inline_keyboard", []) for b in r]


def test_history_screen_lists_booking_and_attendance_in_order(flow) -> None:
    run = partial(handle_bookings, now_ms=NOW)
    flow.run(run, op="add_slot", arg="2027-01-20 15:00 60 Разбор")
    flow.run(run, op="add_slot", arg="2027-01-22 15:00 60 Сессия")
    flow.run(run, op="book", arg="1", user_id="cust-000042")
    _, cbs = _screen(flow, "cpm:customer:cust-000042")
    assert "cpm:cust-time:cust-000042" in cbs
    text, _ = _screen(flow, "cpm:cust-time:cust-000042")
    assert "• 20.01.2027 · Запись — Разбор" in text and "Посещение — не отмечено" in text
    assert "неактуальна" in _screen(flow, "cpm:cust-time:nobody")[0]


def test_format_lines_shows_tail_with_hidden_notice() -> None:
    es = [ct.Entry(NOW + i * 86_400_000, "booking", "Запись", str(i)) for i in range(10)]
    lines = ct.format_lines(es, max_entries=3)
    assert lines[0] == "• Показаны последние 3 из 10 событий" and lines[-1].endswith("— 9")
    with pytest.raises(ValueError):
        ct.format_lines(es, max_entries=0)
    with pytest.raises(ValueError):
        ct.Entry(-1, "x", "y")


def test_cancelled_booking_keeps_customer_card_after_slot_is_rebooked(flow):
    run = partial(handle_bookings, now_ms=NOW)
    flow.run(run, op="add_slot", arg="2027-01-20 15:00 60 Первая встреча")
    flow.run(run, op="book", arg="1", user_id="cust-000042")
    flow.run(run, op="cancel", arg="1", user_id="cust-000042")
    flow.run(run, op="book", arg="1", user_id="cust-000043")
    text, buttons = _screen(flow, "cpm:customers:0")
    assert "Клиент 000042" in text and "cpm:customer:cust-000042" in buttons
    assert "cpm:customer:cust-000043" in buttons
    text, buttons = _screen(flow, "cpm:customer:cust-000042")
    assert "Неактуальна" not in text and "cpm:cust-time:cust-000042" in buttons
    history, _ = _screen(flow, "cpm:cust-time:cust-000042")
    assert "Запись отменена" in history and "Первая встреча" in history
    other, _ = _screen(flow, "cpm:cust-time:cust-000043")
    assert "Запись отменена" not in other and "Запись — Первая встреча" in other


def test_native_customer_callback_and_cancelled_history_are_scoped_to_business(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    for bid in ("b1", "b2"):
        _open_business(flow, bid)
    run = partial(handle_bookings, now_ms=NOW)
    flow.run(run, op="add_slot", arg="2027-01-20 15:00 60 Встреча первой организации", business_id="b1")
    flow.run(run, op="add_slot", arg="2027-01-21 15:00 60 Другая организация", business_id="b2")
    # The canonical inbound path binds external identities to their provider account.
    ctx = dict(tenant_id="t1", user_id="77", channel="vk", provider_account_id="900", business_id="b1")
    for op in ("book", "cancel"):
        assert handle_bookings({**ctx, "op": op, "arg": "1"}, flow.effects, flow.env, event_store=flow.store, now_ms=NOW)["ok"]
    expected = ct.customer_ref("vk:900:77")
    assert expected.startswith("~")
    def screen(data, bid):
        flow.run(partial(handle_business_ops_summary, now_ms=LATER), op="cockpit", arg=data, business_id=bid)
        msg = flow.effects.sent[-1]
        return msg["text"], [b["callback_data"] for row in (msg.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
    _, buttons = screen("cpm:customers:0", "b1")
    assert f"cpm:customer:{expected}" in buttons
    _, buttons = screen(f"cpm:customer:{expected}", "b1")
    assert f"cpm:cust-time:{expected}" in buttons
    text, _ = screen(f"cpm:cust-time:{expected}", "b1")
    assert "Запись отменена" in text and "Встреча первой организации" in text
    assert "Другая организация" not in text
    text, buttons = screen("cpm:customers:0", "b2")
    assert f"cpm:customer:{expected}" not in buttons
    text, _ = screen(f"cpm:cust-time:{expected}", "b2")
    assert "неактуальна" in text and "Встреча первой организации" not in text


def test_stale_cancellation_does_not_invent_history_for_new_participant():
    base = dict(step="slot_opened", slot_id="s", title="T", starts_at_ms=NOW+10**6, duration_min=60)
    facts = [base,
             dict(step="booked", slot_id="s", customer_id="first", revision=1, interval_contract=2),
             dict(step="booking_cancelled", slot_id="s", customer_id="first", revision=1),
             dict(step="booked", slot_id="s", customer_id="second", revision=2, interval_contract=2),
             dict(step="booking_cancelled", slot_id="s", customer_id="first", revision=1)]
    entries = ct.lifecycle_entries([(NOW+i, fact) for i, fact in enumerate(facts)])
    assert [entry.kind for entry in entries["first"]] == ["booking:booking_cancelled"]
    assert "second" not in entries


def test_customer_history_pages_preserve_exact_snapshot_and_scope():
    entries = [ct.Entry(NOW + n, "note", f"Событие {n:02d}") for n in range(19)]
    customer = "customer-identity-with-a-long-stable-reference"
    first, newer, older = ct.history_page(entries, business_id="one", customer_id=customer)
    assert newer is None and older is not None and len(older[1].encode()) <= 64
    assert "Событие 18" in "\n".join(first) and "Событие 10" not in "\n".join(first)
    parsed = cp.parse(older[1])
    assert ct.resolve_customer_ref(parsed.args[0], [customer]) == customer
    second, newer, older = ct.history_page(entries, business_id="one", customer_id=customer, cursor=parsed.args[1])
    assert newer and older and "Событие 10" in "\n".join(second) and "Событие 18" not in "\n".join(second)
    third, newer, older = ct.history_page(entries, business_id="one", customer_id=customer, cursor=cp.parse(older[1]).args[1])
    assert newer and older is None and "Событие 00" in "\n".join(third) and "Событие 03" not in "\n".join(third)
    with pytest.raises(ValueError):
        ct.history_page(entries + [ct.Entry(NOW + 100, "note", "Новая запись")], business_id="one", customer_id=customer, cursor=parsed.args[1])
    with pytest.raises(ValueError):
        ct.history_page(entries, business_id="two", customer_id=customer, cursor=parsed.args[1])
    with pytest.raises(ValueError):
        ct.history_page(entries, business_id="one", customer_id="other", cursor=parsed.args[1])
