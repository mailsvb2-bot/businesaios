from __future__ import annotations

from functools import partial

from runtime.handler_impl.domains.business_flow_ops import handle_business_admin as H


def test_directions_lifecycle_keeps_history(flow) -> None:
    run = partial(flow.run, H)
    assert "создано" in run(op="direction_add", arg="Йога | утренние группы")[1]
    assert "уже есть" in run(op="direction_add", arg="йога")[1]
    run(op="direction_goal", arg="1 | 20 учеников")
    run(op="direction_edit", arg="1 | Хатха-йога")
    run(op="offering_add", arg="group | Утро | 7:00 | 1")
    text = run(op="direction", arg="1")[1]
    assert "Хатха-йога" in text and "20 учеников" in text and "Утро (группа)" in text
    run(op="direction_archive", arg="1")
    assert "Пока пусто" in run(op="directions")[1]
    assert "Хатха-йога" in run(op="directions", arg="archived")[1]
    run(op="direction_restore", arg="1")
    assert "Хатха-йога" in run(op="directions")[1]


def test_offerings_and_formats(flow) -> None:
    run = partial(flow.run, H)
    assert "выключен" in run(op="offering_add", arg="online | Вебинар")[1]
    run(op="format_on", arg="online")
    assert "добавлено" in run(op="offering_add", arg="онлайн | Вебинар | zoom")[1]
    assert "активные предложения" in run(op="format_off", arg="online")[1]
    run(op="offering_retire", arg="1")
    assert "Пока пусто" in run(op="offerings")[1]
    assert "Уже так" not in run(op="format_off", arg="online")[1]
    assert "▫️ online" in run(op="formats")[1]


def test_business_profile(flow) -> None:
    run = partial(flow.run, H)
    assert "неизвестный" in run(op="profile_set", arg="Йога | Mars/Base")[1]
    run(op="profile_set", arg="Студия йоги | Asia/Yekaterinburg")
    text = run(op="profile")[1]
    assert "Студия йоги" in text and "Asia/Yekaterinburg" in text


def test_slot_bound_to_offering_and_business_timezone(flow) -> None:
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings

    run = partial(flow.run, H)
    run(op="offering_add", arg="individual | Разбор | 1:1")
    run(op="profile_set", arg="Студия | Asia/Yekaterinburg")
    book = partial(flow.run, partial(handle_bookings, now_ms=1_800_000_000_000))
    assert "не найдено" in book(op="add_slot", arg="2027-01-20 15:00 60 #2")[1]
    book(op="add_slot", arg="2027-01-20 15:00 60 #1")
    fact = flow.store.events[-1]["payload"]
    assert fact["title"] == "Разбор" and fact["offering_id"]
    from datetime import UTC, datetime

    assert fact["starts_at_ms"] == int(datetime(2027, 1, 20, 10, 0, tzinfo=UTC).timestamp() * 1000)


def test_payment_linked_to_customer() -> None:
    from application.business_flows import admin

    change, _ = admin.record_payment(admin.replay([]), "Разбор | 1500 RUB | P-1 | cust42")
    assert change["customer_id"] == "cust42"
    assert admin.replay([change]).payments[change["payment_id"]].customer_id == "cust42"
    plain, _ = admin.record_payment(admin.replay([]), "Разбор | 1500 RUB | P-2")
    assert "customer_id" not in plain


def test_rename_and_restore_offering():
    from application.business_flows import catalog as cg

    fmt = next(iter(cg.DEFAULT_ON))
    f = [cg.create_offering(cg.Catalog(), f"{fmt} | йога | утро")]
    c = cg.replay(f)
    r = cg.rename_offering(c, "1 | пилатес")
    assert (
        r["step"] == "offering_renamed"
        and cg.rename_offering(c, f"1 | {c.offerings[f[0]['offering_id']].title}") is None
    )
    f += [r, cg.retire_offering(cg.replay([*f, r]), "1")]
    c = cg.replay(f)
    assert not cg.active_offerings(c)
    f.append(cg.restore_offering(c, "1"))
    c = cg.replay(f)
    assert cg.active_offerings(c)[0].title == r["title"]


def test_offering_direction_bind_and_unbind() -> None:
    from application.business_flows import catalog as cg_

    facts = [cg_.create_direction(cg_.Catalog(), "Йога | утро")]
    c = cg_.replay(facts)
    c.formats.add(next(iter(cg_.FORMATS)))
    fmt = next(iter(c.formats))
    facts += [{"step": "format_toggled", "format": fmt, "enabled": True}, cg_.create_offering(c, f"{fmt} | Абонемент")]
    c = cg_.replay(facts)
    ch = cg_.bind_offering(c, "1 | 1")
    facts.append(ch)
    c = cg_.replay(facts)
    assert next(iter(c.offerings.values())).direction_id == ch["direction_id"]
    assert "Абонемент" in cg_.direction_text(c, "1")
    assert cg_.bind_offering(c, "1 | 1") is None
    facts.append(cg_.bind_offering(c, "1 | -"))
    assert next(iter(cg_.replay(facts).offerings.values())).direction_id is None


def test_profile_details_extract_review_confirm(flow) -> None:
    from application.business_flows import catalog as cg

    d = cg.extract_profile_details("Услуги: хатха, йога-нидра; Город: Казань\nЦены: от 1 500 ₽. Пишите @yoga_kzn или +7 900 123-45-67")
    assert d["services"] == ["хатха", "йога-нидра"] and d["geo"] == ["Казань"]
    assert d["prices"] == ["1 500 ₽"] and d["contacts"] == ["+7 900 123-45-67", "@yoga_kzn"]
    assert "audiences" not in d  # never guessed
    run = partial(flow.run, H)
    assert "ничего не распознано" in run(op="profile_details", arg="просто текст")[1]
    assert "сначала" in run(op="profile_confirm")[1]
    review = run(op="profile_details", arg="Услуги: хатха; Город: Казань")[1]
    assert "Я правильно понял" in review and "• Услуги: хатха" in review and "География: Казань" in review
    assert "не подтверждены" in run(op="profile")[1]
    assert "подтверждены." in run(op="profile_confirm")[1]
    assert "Уже" in run(op="profile_confirm")[1]
    assert "✅ Детали подтверждены" in run(op="profile")[1]
    run(op="profile_details", arg="Услуги: хатха, пилатес")  # new details reset confirmation
    assert "не подтверждены" in run(op="profile")[1]


DAY = 86_400_000
T0 = 1_780_000_000_000


def test_offering_process_freeze_retention_purge_and_rebuild(flow) -> None:
    at = lambda t: partial(flow.run, partial(H, now_ms=t))  # noqa: E731
    at(T0)(op="offering_add", arg="group | Утро | 7:00")
    assert "активен" in at(T0)(op="offering_process", arg="1")[1]
    at(T0)(op="offering_retire", arg="1")
    assert "заморожен" in at(T0)(op="offering_process", arg="a 1")[1]
    assert "Нечего очищать" in at(T0 + 6 * DAY)(op="offering_process_purge")[1]
    assert "Всего: 1" in at(T0 + 7 * DAY)(op="offering_process_purge")[1]
    assert "Нечего очищать" in at(T0 + 8 * DAY)(op="offering_process_purge")[1]  # idempotent
    assert "Утро" in flow.run(H, op="offering_restore")[1]
    assert "очищен" in at(T0 + 8 * DAY)(op="offering_process", arg="a 1")[1]
    flow.run(H, op="offering_restore", arg="1")
    text = at(T0 + 9 * DAY)(op="offering_process", arg="1")[1]
    assert "активен" in text and "customer_intake" in text  # rebuilt with default mechanics


def test_commerce_limits_check_and_idempotent_expansion(flow) -> None:
    run = partial(flow.run, H)
    assert "сотрудники: 1/5" in run(op="commerce")[1] and "/commerce_expand" not in run(op="commerce")[1]
    assert "входит в тариф" in run(op="commerce_check", arg="staff_seat 4")[1]
    assert "нужен больший тариф" in run(op="commerce_check", arg="staff_seat 5")[1]
    assert "sku:" in run(op="commerce_check", arg="gpu 1")[1]
    run(op="setting", arg="plan.staff_seat = 1")
    assert "/commerce_expand" in run(op="commerce")[1]
    assert "зарегистрирован (обращение billing)" in run(op="commerce_expand")[1]
    assert "уже зарегистрирован" in run(op="commerce_expand")[1]


def test_catalog_and_slot_never_choose_another_business(flow):
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    from tests.unit.business_flows.test_brand_discovery import _open_business

    run = partial(flow.run, H)
    book = partial(flow.run, partial(handle_bookings, now_ms=1_800_000_000_000))
    # Genuine pre-business history is not automatically transferred to either business.
    run(op="offering_add", arg="individual | Legacy private")
    for business in ("b1", "b2"):
        _open_business(flow, business)
    run(op="direction_add", arg="First", business_id="b1")
    run(op="direction_add", arg="Second", business_id="b2")
    run(op="offering_add", arg="individual | Alpha | Secret A | 1", business_id="b1")
    run(op="offering_add", arg="individual | Zebra | Secret B | 1", business_id="b2")
    first = run(op="offerings", arg="", business_id="b1")[1]
    second = run(op="offerings", arg="", business_id="b2")[1]
    assert "Alpha" in first and "Zebra" not in first and "Legacy private" not in first
    assert "Zebra" in second and "Alpha" not in second and "Legacy private" not in second
    before = len(flow.store.events)
    assert "Выберите" in run(op="offering_add", arg="individual | No scope")[1]
    assert "Выберите" in run(op="offering_add", arg="individual | Foreign", business_id="outside")[1]
    assert len(flow.store.events) == before
    result, _ = book(op="add_slot", arg="2027-01-20 15:00 60 #1", business_id="b2")
    assert result["ok"]
    fact = flow.store.events[-1]["payload"]
    assert fact["business_id"] == "b2" and fact["title"] == "Zebra"
    assert fact["offering_id"] == next(e["payload"]["offering_id"] for e in flow.store.events
        if e["payload"].get("step") == "offering_created" and e["payload"].get("title") == "Zebra")


def test_catalog_exact_offering_identity_rejects_ambiguous_names():
    import pytest

    from application.business_flows import catalog as cg

    c = cg.Catalog()
    facts = [cg.create_direction(c, "A"), cg.create_direction(c, "B")]
    c = cg.replay(facts)
    a = cg.create_offering(c, "individual | Same | A | 1")
    b = cg.create_offering(c, "individual | Same | B | 2")
    c = cg.replay([*facts, a, b])
    with pytest.raises(ValueError, match="несколько предложений"):
        cg.resolve_slot_title(c, "Same")
    assert cg.resolve_slot_title(c, "#" + b["offering_id"]) == ("Same", b["offering_id"])
    c.offerings[b["offering_id"]].archived = True
    with pytest.raises(ValueError, match="не найдено"):
        cg.resolve_slot_title(c, "#" + b["offering_id"])


def test_catalog_booking_role_scope_remains_strict_with_legacy_flag_off(flow, monkeypatch):
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "0")
    for business in ("b1", "b2"):
        _open_business(flow, business)
    flow.store.events.append({"tenant_id": "t1", "user_id": "admin", "timestamp_ms": 2,
                              "event_type": "admin_role_set", "payload": {"target_user_id": "u1", "role": "operator", "business_id": "b1", "enabled": True}})
    book = partial(flow.run, partial(handle_bookings, now_ms=1_800_000_000_000))
    assert book(op="add_slot", arg="2027-01-20 15:00 60 Consultation", business_id="b1")[0]["ok"]
    assert not book(op="add_slot", arg="2027-01-20 15:00 60 Foreign", business_id="b2")[0]["ok"]
    assert "Выберите" in flow.run(H, op="offering_add", arg="individual | No authority", business_id="b1")[1]
    flow.store.events.append({"tenant_id": "t1", "user_id": "admin", "timestamp_ms": 10,
                              "event_type": "admin_role_set", "payload": {"target_user_id": "u1", "role": "operator", "business_id": "b1", "enabled": False}})
    assert not book(op="add_slot", arg="2027-01-20 15:00 60 Revoked", business_id="b1")[0]["ok"]


def test_catalog_timezones_are_independent_with_legacy_and_canonical_modes(flow, monkeypatch):
    from application.organization.registry import business_timezone
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    from tests.unit.business_flows.test_brand_discovery import _open_business

    run = partial(flow.run, H)
    run(op="profile_set", arg="Legacy | Asia/Tokyo")
    for business in ("b1", "b2"):
        _open_business(flow, business)
    run(op="profile_set", arg="First | Europe/Samara", business_id="b1")
    assert business_timezone(flow.store, tenant_id="t1", business_id="b2") == "Europe/Moscow"
    run(op="profile_set", arg="Second | Asia/Omsk", business_id="b2")
    for canonical in ("0", "1"):
        monkeypatch.setenv("BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED", canonical)
        assert business_timezone(flow.store, tenant_id="t1", business_id="b1") == "Europe/Samara"
        assert business_timezone(flow.store, tenant_id="t1", business_id="b2") == "Asia/Omsk"
    book = partial(flow.run, partial(handle_bookings, now_ms=1_800_000_000_000))
    book(op="add_slot", arg="2027-01-20 15:00 60 Appointment", business_id="b1")
    from datetime import UTC, datetime

    assert flow.store.events[-1]["payload"]["starts_at_ms"] == int(datetime(2027, 1, 20, 11, 0, tzinfo=UTC).timestamp() * 1000)
