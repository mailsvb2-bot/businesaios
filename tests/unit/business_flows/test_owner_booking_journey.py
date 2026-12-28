import pytest

from application.business_flows import bookings as bk
from application.business_flows import owner_booking_journey as ob

NOW = 1_790_000_000_000


def _slots(status="open"):
    return {"s1": bk.Slot("s1", "Йога", NOW + 86_400_000, 60, status=status, customer_id="c" if status == "booked" else "")}


def test_cancel_and_replace_guards():
    assert ob.cancel_slot(_slots(), "s1") == {"step": "slot_closed", "slot_id": "s1"}
    assert ob.cancel_slot(_slots("closed"), "s1") is None
    with pytest.raises(ValueError, match="уже записан"):
        ob.cancel_slot(_slots("booked"), "s1")
    with pytest.raises(ValueError, match="slot_not_found"):
        ob.owner_slot({}, "x")
    facts = ob.replace_slot(_slots(), "s1", "2027-03-01 10:00", 45, now_ms=NOW)
    assert facts[0]["step"] == "slot_closed" and facts[1]["duration_min"] == 45 and facts[1]["title"] == "Йога"
    for st in ("booked", "closed"):
        with pytest.raises(ValueError):
            ob.replace_slot(_slots(st), "s1", "2027-03-01 10:00", 45, now_ms=NOW)


def test_storefront_connect_is_idempotent_and_refuses_staff():
    calls = []

    def ensure(**kw):
        calls.append(kw)
        return "cust-1"
    kw = dict(staff_user_ids={"1"}, business_active=True, business_name="Кофейня", telegram_user_id=77,
              display_name="Оля", ensure_customer=ensure)
    link, fact = ob.connect_storefront_customer([], **kw)
    assert link["customer_id"] == "cust-1" and fact["dedupe_key"] == "public-storefront-open:77"
    assert ob.connect_storefront_customer([fact], **kw)[1] is None
    assert calls[0] == {"channel": "telegram", "external_subject": "77", "display_name": "Оля"}
    with pytest.raises(ValueError, match="публичная"):
        ob.connect_storefront_customer([], **{**kw, "telegram_user_id": 1})
    with pytest.raises(LookupError):
        ob.connect_storefront_customer([], **{**kw, "business_active": False})
    with pytest.raises(ValueError):
        ob.is_storefront_staff({"1"}, True)


def test_guarded_owner_change_cannot_overwrite_same_timestamp_customer_booking(tmp_path):
    from application.business_flows.projection import flow_rows
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    with SqliteEventStore(str(tmp_path / "booking.sqlite")) as store:
        opened = {"step": "slot_opened", "slot_id": "s1", "title": "Service", "starts_at_ms": NOW + 86400000, "duration_min": 60}
        slot = bk.replay([opened])["s1"]
        booked = bk.book({"s1": slot}, slot, customer_id="c", now_ms=NOW)
        guard = {"title": slot.title, "starts_at_ms": slot.starts_at_ms, "duration_min": slot.duration_min, "revision": slot.revision}
        changes = [ob.cancel_slot({"s1": slot}, "s1"), bk.edit(slot, "45", slots={"s1": slot}), bk.reschedule(slot, "2027-03-01 10:00", now_ms=NOW, tz="Europe/Berlin", slots={"s1": slot})]
        for tenant, change in enumerate(changes):
            for fact in [opened, booked, {**change, "owner_open_guard": guard}]:
                store.append_event({"tenant_id": str(tenant), "event_type": "bookings@v1", "user_id": "actor", "timestamp_ms": NOW, "payload": {"business_id": "b", **fact}})
            facts = [fact for _, fact in flow_rows(store, tenant_id=str(tenant), business_id="b", event_type="bookings@v1", strict=True)]
            assert bk.replay(facts)["s1"] == bk.replay([opened, booked])["s1"]
        cancelled = bk.cancel(bk.replay([opened, booked])["s1"], customer_id="c", now_ms=NOW)
        assert ob.booking_slot_view(bk.replay([opened, booked, cancelled])["s1"], [opened, booked, cancelled])["web_editable"] is False



def test_business_local_booking_rejects_dst_gaps_and_folds():
    for text in ("2027-03-28 02:30", "2027-10-31 02:30"):
        with pytest.raises(ValueError, match="ambiguous"):
            ob._local_time(text, "Europe/Berlin")
    assert ob._local_time("2027-03-28 03:30", "Europe/Berlin") == "2027-03-28 03:30"
