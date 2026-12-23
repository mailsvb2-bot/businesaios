from __future__ import annotations

from functools import partial

import pytest

from application.business_flows import bookings as bk
from runtime.handler_impl.domains.business_flow_ops import handle_bookings

NOW = 1_800_000_000_000  # 2027-01-15 08:00 UTC
H = 3_600_000


def test_owner_opens_slot_participant_books_conflict_and_cancel(flow) -> None:
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    _, text = run(op="add_slot", arg="2027-01-20 15:00 90 Разбор бизнеса")
    assert "Слот открыт" in text and "15:00 МСК" in text and "90 мин" in text
    _, text = run(op="list")
    assert "1. 20.01 15:00 МСК · Разбор бизнеса" in text
    out, text = run(op="book", arg="1")
    assert out["ok"] and "Вы записаны" in text
    booked = flow.store.events[-1]["payload"]
    assert booked["customer_id"] == "u1" and len(booked["reminders_at_ms"]) == 3
    _, text = run(op="book", arg="1")
    assert "Пока пусто" not in text and "Не получилось" in text
    _, text = run(op="mine")
    assert "Разбор бизнеса" in text
    _, text = run(op="cancel", arg="1")
    assert "Запись отменена" in text
    assert "1. 20.01" in run(op="list")[1]


def test_other_user_cannot_cancel_foreign_booking(flow) -> None:
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 Консультация")
    run(op="book", arg="1")
    out = handle_bookings(
        {"tenant_id": "t1", "user_id": "u2", "op": "cancel", "arg": "1"},
        flow.effects,
        type("E", (), {"decision": type("D", (), {"decision_id": "d", "correlation_id": "c"})})(),
        event_store=flow.store,
        now_ms=NOW,
    )
    assert out["ok"] and "Не получилось" in flow.effects.sent[-1]["text"]


def test_pull_reminder_delivered_once_when_due(flow) -> None:
    partial(flow.run, partial(handle_bookings, now_ms=NOW))(op="add_slot", arg="2027-01-16 12:00 Встреча")
    partial(flow.run, partial(handle_bookings, now_ms=NOW))(op="book", arg="1")
    start = flow.store.events[0]["payload"]["starts_at_ms"]
    later = partial(flow.run, partial(handle_bookings, now_ms=start - 23 * H))
    assert "Напоминание (за 24 часа)" in later(op="mine")[1]
    assert "Напоминание" not in later(op="mine")[1]
    assert "Напоминание (за 3 часа)" in partial(flow.run, partial(handle_bookings, now_ms=start - 2 * H))(op="mine")[1]
    assert "Напоминание (за 15 минут)" in partial(flow.run, partial(handle_bookings, now_ms=start - H // 6))(op="mine")[1]
    assert "Напоминание" not in partial(flow.run, partial(handle_bookings, now_ms=start - H // 12))(op="mine")[1]


@pytest.mark.parametrize("arg", ["", "2027-13-01 10:00 X", "2020-01-01 10:00 Прошлое", "2027-01-20 10:00 1000 Долго"])
def test_invalid_slots_rejected(arg) -> None:
    with pytest.raises(ValueError):
        bk.parse_slot(arg, now_ms=NOW)


def test_verified_native_booking_customer_journey_never_aliases_telegram(flow, monkeypatch):
    from core.actions.catalog import build_schema_registry
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    for bid in ("b1", "b2"):
        _open_business(flow, bid)
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for day, title in ((20, "Telegram appointment"), (21, "VK appointment"), (22, "MAX appointment")):
        run(op="add_slot", arg=f"2027-01-{day} 15:00 60 {title}", business_id="b1")
    run(op="add_slot", arg="2027-01-23 15:00 60 Other business", business_id="b2")
    run(op="book", arg="1", user_id="77", business_id="b1")

    def native(channel, account, command, *, business="b1", user="77", now=NOW):
        state = map_inbound_to_world_state(InboundMessage(
            tenant_id="t1", user_id=user, channel=channel, text=command,
            transport_message_id="m-1", metadata={"chat_id": "77" if channel=="vk" else "700"},
            verified_business_id=business, verified_provider_account_id=account,
        ))
        act = UnifiedTelegramPolicyV3().propose(state)
        assert act.action == "bookings@v1"
        build_schema_registry().validate(act.action, {"tenant_id": "t1", **act.payload})
        return handle_bookings({"tenant_id": "t1", **act.payload}, flow.effects, flow.env, event_store=flow.store, now_ms=now)

    import re
    _, link_text = run(op="link_channels", arg="1", user_id="77", business_id="b1")
    token = re.search(r"vk: /start ecv_(\S+)", link_text).group(1)
    assert native("vk", "900", "/start ecv_"+token)["ok"]
    assert flow.store.events[-1]["payload"]["step"]=="channel_verified"
    assert flow.store.events[-1]["payload"]["external_subject"]=="vk:900:77"
    native("vk", "900", "/slots")
    assert "VK appointment" in flow.effects.sent[-1]["text"]
    assert "Other business" not in flow.effects.sent[-1]["text"]
    native("vk", "900", "/my_bookings")
    assert "Пока пусто" in flow.effects.sent[-1]["text"]
    assert native("vk", "900", "/book 1")["ok"]
    msg = flow.effects.sent[-1]
    assert msg["channel"] == "vk" and msg["business_id"]=="b1" and msg["user_id"]=="77"
    assert msg["track_payload"]["_provider_native"] == {"provider_account_id":"900","peer_id":"77"}
    assert flow.store.events[-1]["payload"]["customer_id"] == "vk:900:77" and msg["track_event_type"] is None
    native("max", "901", "/my_bookings")
    assert "Пока пусто" in flow.effects.sent[-1]["text"]
    assert native("max", "901", "/book 1")["ok"]
    msg = flow.effects.sent[-1]
    assert msg["channel"] == "max" and flow.store.events[-1]["payload"]["customer_id"] == "max:901:77" and msg["track_event_type"] is None
    assert msg["track_payload"]["_provider_native"] == {"provider_account_id":"901","chat_id":""}
    flow.effects.sent.clear()
    run(op="reschedule_slot", arg="3 2027-01-23 15:00", business_id="b1")
    notification = next(m for m in flow.effects.sent if "Время изменено" in m["text"])
    assert notification["channel"]=="max" and notification["user_id"]=="77"
    assert notification["track_payload"]["_provider_native"]["provider_account_id"]=="901"
    native("vk", "900", "/my_bookings")
    assert "VK appointment" in flow.effects.sent[-1]["text"]
    assert "Telegram appointment" not in flow.effects.sent[-1]["text"]
    native("vk", "999", "/cancel_booking 1")
    assert "Не получилось" in flow.effects.sent[-1]["text"]
    assert flow.effects.sent[-1]["track_event_type"] is None
    original_count = len(flow.effects.sent)
    blocked = native("vk", "", "/my_bookings")
    assert not blocked["ok"] and len(flow.effects.sent)==original_count
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "0")
    blocked = native("vk", "900", "/my_bookings")
    assert not blocked["ok"] and len(flow.effects.sent)==original_count
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    assert "Telegram appointment" in run(op="mine", user_id="77", business_id="b1")[1]
    vk_slot = next(s for s in bk.replay([e["payload"] for e in flow.store.events if e["event_type"]=="bookings@v1"]).values() if s.customer_id=="vk:900:77")
    flow.run(partial(handle_bookings, now_ms=vk_slot.starts_at_ms-60*60_000), op="dispatch", business_id="b1")
    reminder = next(m for m in flow.effects.sent if (m.get("track_payload") or {}).get("step")=="reminder_sent" and m["channel"]=="vk")
    assert reminder["user_id"]=="77" and reminder["track_payload"]["_provider_native"]["provider_account_id"]=="900"
    assert native("vk", "900", "/cancel_booking 1")["ok"]
    native("max", "901", "/my_bookings")
    assert "MAX appointment" in flow.effects.sent[-1]["text"]


def test_native_booking_and_cancellation_survive_pending_ack(flow, monkeypatch):
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    _open_business(flow, "b1")
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 60 Consultation", business_id="b1")
    def pending(**kwargs):
        flow.effects.sent.append(kwargs)
        return {"ok": False, "meta": {"mode": "approval_required", "approval_id": "approval-1"}}
    monkeypatch.setattr(flow.effects, "send_message", pending)
    ctx = dict(tenant_id="t1", user_id="77", channel="vk", provider_account_id="900", business_id="b1")
    def command(op, arg=""):
        return handle_bookings({**ctx, "op": op, "arg": arg}, flow.effects, flow.env, event_store=flow.store, now_ms=NOW)
    assert not command("book", "1")["ok"]
    slot, = bk.replay([e["payload"] for e in flow.store.events if e["event_type"]=="bookings@v1"]).values()
    assert slot.customer_id=="vk:900:77" and slot.status=="booked"
    assert flow.effects.sent[-1]["track_event_type"] is None
    assert "Consultation" in (command("mine") and flow.effects.sent[-1]["text"])
    assert not command("cancel", "1")["ok"]
    slot, = bk.replay([e["payload"] for e in flow.store.events if e["event_type"]=="bookings@v1"]).values()
    assert slot.status=="open" and not slot.customer_id
    assert flow.effects.sent[-1]["track_event_type"] is None


def test_stale_booking_and_cancellation_facts_cannot_replace_current_participant():
    base = dict(step="slot_opened", slot_id="s", title="T", starts_at_ms=NOW+H, duration_min=60)
    opened = bk.replay([base])
    first = bk.book(opened, opened["s"], customer_id="vk:9:1", now_ms=NOW)
    stale = bk.book(opened, opened["s"], customer_id="max:9:1", now_ms=NOW)
    assert bk.replay([base, first, stale])["s"].customer_id == first["customer_id"]
    cancel = bk.cancel(bk.replay([base, first])["s"], customer_id=first["customer_id"], now_ms=NOW)
    reopened = bk.replay([base, first, cancel])
    fresh = bk.book(reopened, reopened["s"], customer_id="max:9:1", now_ms=NOW)
    current = bk.replay([base, first, cancel, fresh, cancel])["s"]
    assert current.status == "booked" and current.customer_id == fresh["customer_id"] and current.revision == 2



def test_customer_button_booking_is_scope_revision_bound_and_persisted_before_ack(flow, monkeypatch):
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from tests.unit.business_flows.test_brand_discovery import _open_business

    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    for bid in ("b1", "b2"):
        _open_business(flow, bid)
        flow.run(partial(handle_bookings, now_ms=NOW), op="add_slot",
                 arg="2027-01-21 15:00 60 Consultation", business_id=bid)

    def visit(channel, account, command, *, business="b1", user="77", callback=False):
        msg = InboundMessage(tenant_id="t1", user_id=user, channel=channel, text=command,
            transport_message_id="m", metadata={"chat_id": user, **({"callback_data": command, "callback_query_id": "cb"} if callback else {})},
            verified_business_id=business, verified_provider_account_id=account)
        act = UnifiedTelegramPolicyV3().propose(map_inbound_to_world_state(msg))
        assert act.action == "bookings@v1", act
        handle_bookings({"tenant_id": "t1", **act.payload}, flow.effects, flow.env, event_store=flow.store, now_ms=NOW)
        return flow.effects.sent[-1]

    def button(msg, prefix):
        return next(b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row
                    if b["callback_data"].startswith(prefix))

    for channel, account in (("telegram", "800"), ("vk", "900"), ("max", "901")):
        listing = visit(channel, account, "/slots")
        pick = button(listing, "bk:book:")
        # Identical slot IDs exist in two businesses. A button issued by one
        # can never book the same-looking slot at the other business.
        assert "устарела" in visit(channel, account, pick, business="b2", callback=True)["text"]
        assert "устарела" in visit(channel, account, pick, user="78", callback=True)["text"]
        confirmation = visit(channel, account, pick, callback=True)
        assert "Вы записаны" in confirmation["text"] and confirmation["track_event_type"] is None
        assert confirmation["callback_query_id"] == "cb"
        assert "устарела" in visit(channel, account, pick, callback=True)["text"]
        mine = visit(channel, account, "/my_bookings")
        cancel = button(mine, "bk:cancel:")
        preview = visit(channel, account, cancel, callback=True)
        assert "Подтвердите отмену" in preview["text"]
        assert bk.replay([e["payload"] for e in flow.store.events if e["event_type"] == "bookings@v1" and e["payload"].get("business_id") == "b1"]).popitem()[1].status == "booked"
        confirm = button(preview, "bk:confirm:")
        assert "устарела" in visit(channel, account, confirm, user="78", callback=True)["text"]
        assert "Запись отменена" in visit(channel, account, confirm, callback=True)["text"]
        assert "устарела" in visit(channel, account, pick, callback=True)["text"]
    assert sum(e["payload"].get("step") == "booked" for e in flow.store.events) == 3


def test_revisioned_booking_facts_accept_only_one_overlapping_slot():
    slots = [dict(step="slot_opened", slot_id=sid, title=sid, starts_at_ms=NOW+H, duration_min=60) for sid in ("a", "b")]
    facts = [*slots, {"step": "booked", "slot_id": "a", "customer_id": "same", "revision": 1},
             {"step": "booked", "slot_id": "b", "customer_id": "same", "revision": 1}]
    state = bk.replay(facts)
    assert state["a"].status == "booked" and state["b"].status == "open"
    facts.append({"step": "booked", "slot_id": "b", "customer_id": "another", "revision": 1})
    assert bk.replay(facts)["b"].customer_id == "another"


def test_booking_button_stale_after_owner_edits_displayed_terms(flow):
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 60 Consultation")
    run(op="list")
    button = next(b["callback_data"] for row in flow.effects.sent[-1]["reply_markup"]["inline_keyboard"]
                  for b in row if b["callback_data"].startswith("bk:book:"))
    slot = flow.store.events[0]["payload"]["slot_id"]
    flow.store.events.append({"tenant_id": "t1", "user_id": "owner", "event_type": "bookings@v1",
                              "timestamp_ms": 1, "payload": {"step": "slot_edited", "slot_id": slot,
                                                               "duration_min": 90, "title": "Changed"}})
    assert "устарела" in run(op="book", arg="pick:" + button.rsplit(":", 1)[1])[1]
    assert not any(e["payload"].get("step") == "booked" for e in flow.store.events)


def test_losing_telegram_booking_claim_cannot_emit_success(flow):
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 60 Consultation")
    real = flow.effects.track_event
    def conflict(**kwargs):
        competing = {**kwargs, "user_id": "another", "payload": {**kwargs["payload"], "user_id": "another", "customer_id": "another"}}
        real(**competing)
        return real(**kwargs)
    flow.effects.track_event = conflict
    out, text = run(op="book", arg="1")
    assert out["ok"] and "Запись изменилась" in text and "Вы записаны" not in text
    assert bk.replay([e["payload"] for e in flow.store.events]).popitem()[1].customer_id == "another"


def test_booking_pages_serialize_into_both_native_providers(flow):
    import json

    from runtime.business_autonomy.provider_payload_normalizers import (
        _vk_keyboard_from_reply_markup,
        max_keyboard_from_reply_markup,
    )

    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for day in range(20, 27):
        run(op="add_slot", arg=f"2027-01-{day} 15:00 60 Consultation {day}")
    run(op="list")
    msg = flow.effects.sent[-1]
    assert "Страница 1/2" in msg["text"] and "Consultation 26" not in msg["text"]
    assert "/slots page:1" in msg["text"]  # MAX text fallback while its native-button flag is off
    vk = json.loads(_vk_keyboard_from_reply_markup(msg["reply_markup"]))
    max_rows = max_keyboard_from_reply_markup(msg["reply_markup"])
    tokens = {b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row}
    assert vk["inline"] is True and tokens == {json.loads(b["action"]["payload"])["callback_data"] for row in vk["buttons"] for b in row}
    assert tokens == {b["payload"] for row in max_rows for b in row}
    run(op="list", arg="page:1")
    assert "7. " in flow.effects.sent[-1]["text"] and "Consultation 26" in flow.effects.sent[-1]["text"]


def test_full_interval_guard_same_customer_preserves_legacy_replay_and_race_winner():
    opened = [dict(step="slot_opened", slot_id=sid, title=sid, starts_at_ms=NOW+offset, duration_min=60)
              for sid, offset in (("a", H), ("b", H+H//2), ("c", 2*H))]
    slots = bk.replay(opened)
    a, b, c = [bk.book(slots, slots[sid], customer_id="cust", now_ms=NOW) for sid in ("a", "b", "c")]
    state = bk.replay(opened+[a,b,c])
    assert state["a"].status == state["c"].status == "booked"
    assert state["b"].status == "open"
    # Old overlapping historical facts must not disappear during replay.
    legacy = [{k:v for k,v in item.items() if k != "interval_contract"} for item in (a,b)]
    assert [s.status for s in bk.replay(opened+legacy).values()][:2] == ["booked", "booked"]
    with pytest.raises(ValueError,match="booking_time_conflict"):
        bk.book(state,state["b"],customer_id="cust",now_ms=NOW)
    assert bk.book(state,state["b"],customer_id="other",now_ms=NOW)["customer_id"] == "other"


def test_customer_interval_and_owner_schedule_paths_never_ack_conflicting_changes(flow):
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    for arg in ("2027-01-20 15:00 60 First", "2027-01-20 15:30 60 Conflict", "2027-01-20 16:00 60 Adjacent"):
        run(op="add_slot",arg=arg)
    assert "Вы записаны" in run(op="book",arg="1",user_id="cust")[1]
    assert "пересекается" in run(op="book",arg="1",user_id="cust")[1]
    assert "Вы записаны" in run(op="book",arg="2",user_id="cust")[1]
    def state():
        return bk.replay([e["payload"] for e in flow.store.events])
    before=state()
    count=len(flow.store.events)
    for op,arg in (("edit_slot","1 90"),("reschedule_slot","3 2027-01-20 15:30")):
        assert "Расписание не изменено" in run(op=op,arg=arg)[1]
        assert state()==before and len(flow.store.events)==count
    assert "Обновлено" in run(op="edit_slot",arg="1 45")[1]
    assert "Перенесено" in run(op="reschedule_slot",arg="3 2027-01-20 15:45")[1]
    assert sum(s.status=="booked" for s in state().values())==2


def test_booked_terms_edit_notifies_and_reuses_only_confirmed_milestones(flow):
    run = partial(flow.run, partial(handle_bookings, now_ms=NOW))
    run(op="add_slot", arg="2027-01-20 15:00 60 Consultation")
    run(op="book", arg="1", user_id="cust")
    start = flow.store.events[0]["payload"]["starts_at_ms"]
    near = partial(flow.run, partial(handle_bookings, now_ms=start-23*H))
    assert "Напоминание (за 24 часа)" in near(op="mine", user_id="cust")[1]
    before = len(flow.effects.sent)
    assert "Обновлено" in near(op="edit_slot", arg="1 90 Changed", user_id="owner")[1]
    facts = [e["payload"] for e in flow.store.events if e["event_type"]=="bookings@v1"]
    slot = next(iter(bk.replay(facts).values()))
    assert slot.revision == 2 and slot.duration_min == 90 and slot.title == "Changed"
    assert (slot.slot_id, 1440, 2) in bk.sent_reminders(facts)
    assert len([n for n in flow.effects.sent[before:] if n.get("user_id")=="cust" and "Условия записи изменены" in n["text"]]) == 1
    assert "Напоминание" not in near(op="mine",user_id="cust")[1]
    next_due = partial(flow.run,partial(handle_bookings,now_ms=start-2*H))
    assert "Changed (90 мин)" in next_due(op="mine",user_id="cust")[1]
    assert "Напоминание" not in next_due(op="mine",user_id="cust")[1]


def test_legacy_terms_edits_do_not_rewrite_old_revision_or_accepted_reminders():
    opened=dict(step="slot_opened",slot_id="slot",title="Old",starts_at_ms=NOW+H,duration_min=60)
    booked=dict(step="booked",slot_id="slot",customer_id="cust",revision=1)
    sent=dict(step="reminder_sent",slot_id="slot",revision=1,minutes=1440)
    before=bk.replay([opened,booked])["slot"]
    legacy={k:v for k,v in bk.edit_fact(before,title="Historical",duration=90).items() if k not in {"terms_contract","revision"}}
    state=bk.replay([opened,booked,sent,legacy])["slot"]
    assert state.title=="Historical" and state.revision==1
    assert bk.sent_reminders([opened,booked,sent,legacy])=={("slot",1440,1)}
    edit=bk.edit_fact(state,title="New",duration=75)
    move=bk.reschedule_fact(state,NOW+3*H,now_ms=NOW)
    composite={"step":"series_rescheduled","interval_contract":bk.INTERVAL_CONTRACT,"changes":[edit,move]}
    moved=bk.replay([opened,booked,sent,legacy,composite])["slot"]
    assert moved.revision==2 and moved.starts_at_ms==NOW+3*H and moved.duration_min==75
    assert ("slot",1440,2) not in bk.sent_reminders([opened,booked,sent,legacy,composite])
