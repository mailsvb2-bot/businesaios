from __future__ import annotations

from functools import partial

from application.business_flows import retention as rt
from application.business_flows.bookings import Slot
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_sales_pipeline

NOW = 1_800_000_000_000
DAY = 86_400_000


def test_cohorts_exclude_recent_and_future_customers() -> None:
    old = NOW - 60 * DAY
    slots = {
        "a": Slot("a", "x", old, 60, "booked", "anna"),
        "b": Slot("b", "x", old - DAY, 60, "booked", "anna"),
        "c": Slot("c", "x", old, 60, "booked", "boris"),
        "d": Slot("d", "x", NOW - 5 * DAY, 60, "booked", "vera"),
        "e": Slot("e", "x", old, 60, "booked", "gleb"),
        "f": Slot("f", "x", NOW + DAY, 60, "booked", "gleb"),
    }
    got = rt.candidates(slots, now_ms=NOW)
    assert [(c.customer_id, c.cohort) for c in got] == [("anna", "repeat"), ("boris", "winback")]


def test_inactivity_uses_booking_end_and_excludes_an_ongoing_booking() -> None:
    old = NOW - 60 * DAY
    edge = NOW - 45 * DAY
    slots = {
        "a": Slot("a", "x", old, 60, "booked", "anna"),
        "b": Slot("b", "x", NOW - 60_000, 60, "booked", "anna"),
        "c": Slot("c", "x", edge, 60, "booked", "boris"),
    }
    assert not rt.candidates(slots, now_ms=NOW)
    got = rt.candidates({"c": slots["c"]}, now_ms=NOW + 60 * 60_000)
    assert [(c.customer_id, c.inactive_days, c.last_ms) for c in got] == [("boris", 45, edge)]


def test_reactivate_creates_lead_once_and_never_sends(flow) -> None:
    then = NOW - 60 * DAY
    book = partial(flow.run, partial(handle_bookings, now_ms=then - DAY), business_id="b1")
    book(op="add_slot", arg="2026-11-16 15:00 60 Разбор")
    book(op="book", arg="1", user_id="anna")
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOW), business_id="b1")
    out, text = sales(op="retention")
    assert "• anna" in text and "прошлых записей: 1" in text
    assert "Посещение по записи не подтверждено" in text
    code = text.split("/reactivate ", 1)[1].split()[0]
    n = len(flow.store.events)
    assert "код из /retention" in sales(op="reactivate", arg="1")[1]
    assert len(flow.store.events) == n
    _, text = sales(op="reactivate", arg=code)
    assert "Лид на возврат" in text and "Канал для связи не подтверждён" in text
    assert flow.store.events[-1]["payload"]["source"] == "reactivation:winback"
    assert "уже есть" in sales(op="reactivate", arg=code)[1]
    assert len(flow.store.events) == n + 1
    assert "лид создан" in sales(op="retention")[1]


def test_reactivation_code_does_not_change_recipient_after_the_cohort_reorders():
    import pytest

    from application.business_flows.sales import State

    anna = rt.Candidate("anna", "repeat", 2, NOW - 60 * DAY, 60)
    boris = rt.Candidate("boris", "winback", 1, NOW - 70 * DAY, 70)
    scope = {"tenant_id": "t1", "business_id": "b1"}
    code = rt.candidate_code(anna, **scope)
    assert f"/reactivate {code}" in rt.text([anna, boris], State(), inactive_days=45, **scope)
    fact, selected = rt.prepare(State(), [boris, anna], code, **scope)
    assert selected.customer_id == fact["customer_id"] == "anna"
    with pytest.raises(ValueError, match="больше не подходит"):
        rt.prepare(State(), [boris], code, **scope)
    with pytest.raises(ValueError, match="код из /retention"):
        rt.prepare(State(), [anna], code, tenant_id="t1", business_id="b2")
    with pytest.raises(ValueError, match="код из /retention"):
        rt.prepare(State(), [anna], code, tenant_id="t2", business_id="b1")
    assert fact["lead_id"] == rt.lead_id_for(anna)
