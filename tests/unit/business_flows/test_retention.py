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
    from tests.unit.business_flows.test_brand_discovery import _open_business

    _open_business(flow, "b1")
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


def test_owner_return_metric_requires_new_accepted_booking_and_attendance_in_same_business(flow):
    """Past booking and preparation of a lead alone never establish a return."""
    from application.business_flows.sales import State

    def fact(kind, at, business, **payload):
        flow.store.events.append({"tenant_id": "t1", "user_id": "u1", "event_type": kind,
                                  "timestamp_ms": at, "payload": {"business_id": business, **payload}})

    def visit(business, key, *, booked_at, starts_at, customer="anna"):
        fact("bookings@v1", booked_at - 1, business, step="slot_opened", slot_id=key, title="Встреча",
             starts_at_ms=starts_at, duration_min=60)
        fact("bookings@v1", booked_at, business, step="booked", slot_id=key, customer_id=customer,
             revision=1, interval_contract=2)

    def attendance(business, key, at, status):
        fact("event_series@v1", at, business, step="attendance", slot_id=key, customer_id="anna", status=status)

    def journey(op="journey", business="b1"):
        return flow.run(partial(handle_bookings, now_ms=NOW), op=op, business_id=business)[1]

    old_start = NOW - 70 * DAY
    lead_at = NOW - 10 * DAY
    visit("b1", "old", booked_at=old_start - DAY, starts_at=old_start)
    attendance("b1", "old", old_start + 3_600_000, "attended")
    c = rt.Candidate("anna", "winback", 1, old_start, 60)
    scope = {"tenant_id": "t1", "business_id": "b1"}
    change, _ = rt.prepare(State(), [c], rt.candidate_code(c, **scope), **scope)
    fact("sales_pipeline@v1", lead_at, "b1", **change)
    # A different business can even use the same local customer reference.
    fact("sales_pipeline@v1", lead_at, "b2", step="lead_added", lead_id="other", name="Другой", customer_id="anna")
    visit("b2", "other-slot", booked_at=NOW - 9 * DAY, starts_at=NOW - 8 * DAY)
    attendance("b2", "other-slot", NOW - 8 * DAY + 3_600_000, "attended")
    assert "Лиды: 1 → записи: 1 → пришли: 1" in journey()
    assert "Вернувшиеся клиенты: 0" in journey()
    assert "Вернувшиеся клиенты: 0" in journey("home_owner")
    # Replay of a rejected duplicate booking and later edit of old attendance
    # cannot transform the historical booking into a new accepted return.
    fact("bookings@v1", lead_at + 1, "b1", step="booked", slot_id="old",
         customer_id="anna", revision=1, interval_contract=2)
    attendance("b1", "old", lead_at + 2, "attended")
    assert "Вернувшиеся клиенты: 0" in journey()
    new_start = NOW - 5 * DAY
    visit("b1", "return", booked_at=new_start - DAY, starts_at=new_start)
    assert "Вернувшиеся клиенты: 0" in journey()
    attendance("b1", "return", new_start + 3_600_000, "attended")
    assert "Вернувшиеся клиенты: 1" in journey()
    assert "Вернувшиеся клиенты: 1" in journey("home_owner")
    # Repeated attendance cannot count a customer twice; latest correction wins.
    attendance("b1", "return", new_start + 7_200_000, "attended")
    assert "Вернувшиеся клиенты: 1" in journey()
    attendance("b1", "return", new_start + 10_800_000, "no_show")
    assert "Вернувшиеся клиенты: 0" in journey()
    # Cross-business return never appears in b1.
    assert "Лиды: 1 → записи: 1 → пришли: 1" in journey(business="b2")


def test_registered_business_owner_journey_requires_authorized_scope_even_in_legacy_flag(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "0")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    for bid in ("b1", "b2"):
        _open_business(flow, bid)
    # A scoped staff grant, not the legacy implicit tenant owner with no grants.
    flow.store.events.append({"tenant_id": "t1", "user_id": "u1", "event_type": "admin_role_set",
                              "timestamp_ms": 2, "payload": {"target_user_id": "outsider", "role": "marketing",
                                                             "business_id": "b2", "enabled": True}})
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for op in ("journey", "home_owner"):
        out, text = run(op=op)
        assert not out["ok"] and "Выберите бизнес" in text
        assert "Деньги и путь клиента" not in text
        out, text = run(op=op, business_id="unregistered")
        assert not out["ok"] and "Нет доступа" in text
        assert "Деньги и путь клиента" not in text
        out, text = run(op=op, business_id="b1")
        assert out["ok"] and "Лиды: 0 → записи: 0" in text
        out, text = run(op=op, business_id="b1", user_id="outsider")
        assert not out["ok"] and "Нет доступа" in text
        assert "Деньги и путь клиента" not in text


def test_paid_reactivation_owner_path_uses_scoped_evidence_and_excludes_recent_activity(flow):
    """A first payer at 30 days is eligible even without any booking; no speculative message."""
    def put(kind, when, **p):
        flow.store.events.append({"tenant_id": "t1", "user_id": "u1", "event_type": kind,
                                  "timestamp_ms": when, "payload": {"business_id": "b1", **p}})

    def pay(cid, pid, days, business="b1"):
        put("business_admin@v1", NOW - days * DAY, business_id=business, step="payment_recorded",
            customer_id=cid, payment_id=pid, offering="Курс", amount_minor=1000, currency="RUB", reference=pid)

    pay("first", "p1", 31)
    pay("repeat", "p2", 100)
    pay("repeat", "p3", 91)
    pay("not-yet", "p4", 31)
    pay("not-yet", "p5", 32)
    pay("refunded", "p6", 100)
    put("business_admin@v1", NOW - 99 * DAY, step="payment_refunded", payment_id="p6",
        refund_id="r6", amount_minor=1000)
    pay("recent-contact", "p7", 100)
    put("sales_pipeline@v1", NOW - DAY, step="lead_inbound", lead_id="lc", customer_id="recent-contact",
        source="telegram", dedupe_key="m1", name="recent")
    pay("archive", "p8", 100)
    put("business_admin@v1", NOW - DAY, step="customer_archived", customer_id="archive")
    pay("other", "p9", 100, business="b2")
    pay("future", "p10", -1)
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOW), business_id="b1")
    _, screen = sales(op="retention")
    assert "• first — оплат с ненулевым остатком: 1" in screen
    assert "• repeat — оплат с ненулевым остатком: 2" in screen
    assert all(f"• {cid} " not in screen for cid in
               ("not-yet", "refunded", "recent-contact", "archive", "other", "future"))
    code = [row for row in screen.splitlines() if row.startswith("• first ")][0].split("/reactivate ")[1]
    n = len(flow.store.events)
    _, reply = sales(op="reactivate", arg=code)
    assert "Сообщение не отправлено" in reply
    assert len(flow.store.events) == n + 1
    assert flow.store.events[-1]["payload"]["source"] == "reactivation:one_time_customer"
    assert flow.store.events[-1]["payload"]["customer_id"] == "first"
    assert "уже есть" in sales(op="reactivate", arg=code)[1]
    assert len(flow.store.events) == n + 1
    # Fresh contact revokes even the previously displayed approval code.
    put("sales_pipeline@v1", NOW - 1000, step="lead_inbound", lead_id="f1", customer_id="first",
        source="telegram", dedupe_key="m2", name="first")
    assert "больше не подходит" in sales(op="reactivate", arg=code)[1]


def test_paid_review_code_expires_when_cohort_changes_without_creating_second_cycle():
    import pytest

    from application.business_flows.sales import State

    rows = [(NOW - 30 * DAY, {"step": "payment_recorded", "payment_id": "p", "offering": "x",
                            "amount_minor": 1000, "currency": "RUB", "reference": "p", "customer_id": "c"})]
    early = rt.commercial_candidates({}, rows, [], now_ms=NOW, inactive_days=45)[0]
    later = rt.commercial_candidates({}, rows, [], now_ms=NOW + 60 * DAY, inactive_days=45)[0]
    scope = {"tenant_id": "t1", "business_id": "b1"}
    assert early.cohort == "one_time_customer" and later.cohort == "inactive_customer"
    assert rt.lead_id_for(early) == rt.lead_id_for(later)
    with pytest.raises(ValueError, match="больше не подходит"):
        rt.prepare(State(), [later], rt.candidate_code(early, **scope), **scope)
