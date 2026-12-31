from __future__ import annotations

import re
from functools import partial

import pytest

from application.business_flows import bookings as bk
from application.business_flows import event_channels as ec
from application.business_flows import event_notifications as booking_delivery
from runtime.handler_impl.domains.business_flow_ops import handle_bookings

NOW = 1_800_000_000_000


def _run(flow, now=NOW, **kw):
    return partial(flow.run, partial(handle_bookings, now_ms=now))(**kw)


def test_issue_consume_once_platform_bound_digest_only(flow) -> None:
    _run(flow, op="add_slot", arg="2027-01-20 15:00 Встреча")
    _run(flow, op="book", arg="1")
    _, text = _run(flow, op="link_channels", arg="1 vk")
    tokens = dict(re.findall(r"(\w+): /start ecv_(\S+)", text))
    assert set(tokens) == {"telegram", "vk", "max"}
    fact = flow.store.events[-1]["payload"]
    assert tokens["telegram"] not in str(fact) and all(len(x["digest"]) == 64 for x in fact["links"])
    assert "Не получилось" in _run(flow, op="channel_verify", arg="ecv_" + tokens["vk"])[1]  # telegram vs vk
    out, text = _run(flow, op="channel_verify", arg="/start ecv_" + tokens["telegram"])
    assert "подтверждён" in text and "Согласие" not in text
    assert "already consumed" in _run(flow, op="channel_verify", arg="ecv_" + tokens["telegram"])[1]
    _, text = _run(flow, op="channel_verify", arg="ecv_" + tokens["vk"], platform="vk", user_id="vk:42")
    assert "Согласие на рекламные" in text


def test_expired_and_foreign_booking() -> None:
    s = bk.Slot("s", "T", NOW + 10**7, 60, status="booked", customer_id="c")
    with pytest.raises(ec.LinkRejected):
        ec.issue(s, customer_id="other", now_ms=NOW)
    toks, fact = ec.issue(s, customer_id="c", now_ms=NOW, ttl_seconds=10)
    with pytest.raises(ec.LinkRejected, match="expired"):
        ec.consume([fact], {"s": s}, token=toks["max"], platform="max", external_subject="m1", now_ms=NOW + 61_000)
    with pytest.raises(ValueError):
        ec.marketing_platforms(["email"])
    assert ec.extract_token("start ecv_abc") == "abc" and ec.extract_token("/start cpa_x") is None


def test_due_reminder_mirrors_to_verified_vk_and_max(flow) -> None:
    _run(flow, op="add_slot", arg="2027-01-15 14:00 Встреча")
    _run(flow, op="book", arg="1")
    _, text = _run(flow, op="link_channels", arg="1")
    tokens = dict(re.findall(r"(\w+): /start ecv_(\S+)", text))
    _run(flow, op="channel_verify", arg="ecv_" + tokens["vk"], platform="vk", user_id="vk:42")
    _run(flow, op="channel_verify", arg="ecv_" + tokens["max"], platform="max", user_id="max:77")
    flow.effects.sent.clear()
    _, text = _run(flow, op="dispatch")
    native = [m for m in flow.effects.sent if m.get("channel") in ("vk", "max")]
    assert {m["channel"]: m["user_id"] for m in native} == {"vk": "42", "max": "77"}
    vk = next(m for m in native if m["channel"] == "vk")["track_payload"]["_provider_native"]
    assert vk["provider_key"] == "vk_messaging" and vk["peer_id"] == "42" and vk["random_id"] > 0
    assert all("Напоминание" in m["text"] and not m.get("track_event_type") for m in native)
    assert "1 из 1" in text
    flow.effects.sent.clear()
    _run(flow, op="dispatch")
    assert not [m for m in flow.effects.sent if m.get("channel") in ("vk", "max")]


def test_cancel_rebook_retires_old_reminder_and_unconsumed_messenger_tokens(flow):
    _run(flow, op="add_slot", arg="2027-01-15 14:00 Встреча")
    _run(flow, op="book", arg="1")
    _, text = _run(flow, op="link_channels", arg="1")
    old = dict(re.findall(r"(\w+): /start ecv_(\S+)", text))
    _run(flow, op="channel_verify", arg="ecv_" + old["vk"], platform="vk", user_id="vk:42")
    _run(flow, op="dispatch")
    first = next(m["track_payload"]["_provider_native"]["random_id"] for m in flow.effects.sent if m.get("channel") == "vk")
    assert "Запись отменена" in _run(flow, op="cancel", arg="1")[1]
    assert "Вы записаны" in _run(flow, op="book", arg="1")[1]
    assert "Не получилось" in _run(flow, op="channel_verify", arg="ecv_" + old["max"], platform="max", user_id="max:77")[1]
    assert not ec.channels([e["payload"] for e in flow.store.events])
    _, text = _run(flow, op="link_channels", arg="1")
    new = dict(re.findall(r"(\w+): /start ecv_(\S+)", text))
    _run(flow, op="channel_verify", arg="ecv_" + new["vk"], platform="vk", user_id="vk:42")
    flow.effects.sent.clear()
    _, text = _run(flow, op="dispatch")
    assert "1 из 1" in text
    second = next(m["track_payload"]["_provider_native"]["random_id"] for m in flow.effects.sent if m.get("channel") == "vk")
    assert first != second
    assert not any(m["channel"] == "max" for m in flow.effects.sent)
    flow.effects.sent.clear()
    assert "0 из 0" in _run(flow, op="dispatch")[1]

def test_rejected_stale_cancel_does_not_revoke_new_booking_channel():
    slot = {"step": "slot_opened", "slot_id": "s", "starts_at_ms": NOW+100000, "duration_min": 60}
    def book(rev):
        return {"step": "booked", "slot_id": "s", "customer_id": "c", "revision": rev}
    cancel = {"step": "booking_cancelled", "slot_id": "s", "customer_id": "c", "revision": 1}
    facts = [slot, book(1), cancel, book(2)]
    tokens, issued = ec.issue(bk.replay(facts)["s"], customer_id="c", now_ms=NOW)
    facts.extend([issued, cancel])
    verified = ec.consume(facts, bk.replay(facts), token=tokens["max"], platform="max", external_subject="78", now_ms=NOW)
    facts += [verified, cancel]
    assert ec.channels(facts) == {("s", "c", "max"): "78"}


def test_verified_alternate_route_does_not_duplicate_primary_or_reach_unclaimed_import():
    slot = {"step": "slot_opened", "slot_id": "s", "starts_at_ms": NOW+100000, "duration_min": 60}
    for owner in ("vk:900:77", "cp:unclaimed"):
        facts = [slot, {"step": "booked", "slot_id": "s", "customer_id": owner, "revision": 1},
                 {"step": "channel_verified", "slot_id": "s", "customer_id": owner, "platform": "vk", "external_subject": "vk:900:77"}]
        assert not list(booking_delivery.linked_delivery_routes(facts, bk.replay(facts)["s"], scoped=True))
