"""Automatic organizational messages of public events: reminders and schedule changes."""
from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace

import pytest

from application.business_flows import event_notifications as en
from application.business_flows.projection import flow_payloads
from runtime.handler_impl.domains.business_flow_ops import handle_event_series
from tests.unit.business_flows.test_brand_discovery import _open_business
from tests.unit.business_flows.test_public_event_ops import NOW, _slug

START = int(datetime(2027, 2, 1, 19, tzinfo=UTC).timestamp() * 1000)
MIN = 60_000


@pytest.fixture
def event(flow):
    _open_business(flow, "a")
    flow.effects.ensure_customer_identity = lambda **_: {"ok": True, "customer_id": "c1"}

    def run(op, arg="", *, now=NOW, user="u1", channel="telegram"):
        return flow.run(partial(handle_event_series, now_ms=now), op=op, arg=arg, user_id=user, channel=channel, business_id="a")

    run("pub_create", "Урок | 2027-02-01 19:00 | UTC")
    slug = _slug(flow)

    def join(user, channel="telegram", *, connect=True):
        run("pub_register", f"{slug} | Анна | {user}@example.org", user=user, channel=channel)
        if connect:
            token = run("pub_links", slug, user=user, channel=channel)[1].split(channel + ": /event_verify ")[1].split()[0]
            run("pub_verify", token, user=user, channel=channel)

    def tick(now):
        before = len(flow.effects.sent)
        text = run("pub_notices", now=now)[1]
        return [(m["user_id"], m["text"]) for m in flow.effects.sent[before:-1]], text

    return SimpleNamespace(run=run, slug=slug, join=join, tick=tick, flow=flow)


def _facts(flow):
    return flow_payloads(flow.store, tenant_id="t1", event_type="event_series@v1", business_id="a")


def test_each_reminder_once_and_only_to_people_who_connected_the_messenger(event):
    event.join("77")
    event.join("78", connect=False)
    assert event.tick(START - 1441 * MIN)[0] == []
    for minutes, head in ((1440, "Напоминание"), (180, "Сегодня"), (15, "Скоро начинаем")):
        (user, text), = event.tick(START - minutes * MIN)[0]
        assert user == "77" and head in text and "01.02.2027 19:00 (UTC)" in text and f"/event_room {event.slug}" in text
        assert event.tick(START - minutes * MIN + 1)[0] == []
    assert event.tick(START)[0] == []


def test_late_start_sends_only_the_closest_reminder_and_leaving_stops_them(event):
    event.join("77")
    assert len(event.tick(START - 10 * MIN)[0]) == 1
    event.run("pub_leave_yes", event.slug, user="77")
    assert en.event_notices(_facts(event.flow), business_id="a", now=datetime.fromtimestamp(START / 1000 - 60, UTC)) == {}


def test_moved_event_is_announced_once_and_reminded_of_again(event):
    event.join("77")
    assert len(event.tick(START - 1440 * MIN)[0]) == 1
    edit = f"{event.slug} | 0 | 1 | 2027-02-03 19:00 | 60 | -"
    assert "выключены" in event.run("pub_session_set", edit)[1]
    event.join("79")  # registered after the change: already saw the new time
    (user, text), = event.tick(START - 1430 * MIN)[0]
    assert user == "77" and "Расписание изменено" in text and "03.02.2027 19:00" in text
    assert event.tick(START - 1429 * MIN)[0] == []
    assert {u for u, _ in event.tick(START + 2880 * MIN - 1440 * MIN)[0]} == {"77", "79"}
    # a new room link is not a new time
    event.run("pub_session_set", f"{event.slug} | 1 | 1 | 2027-02-03 19:00 | 60 | https://room.example/x")
    assert event.tick(START + 1441 * MIN)[0] == []


def test_ambiguous_or_pending_delivery_is_never_repeated_but_a_refusal_is(event):
    event.join("77", "max")
    calls, answer = [], [{"ok": False, "meta": {"mode": "blocked"}}, {"ok": False, "meta": {"mode": "approval_required", "approval_id": "x"}}]
    real = event.flow.effects.send_message

    def send(**kw):
        if kw["user_id"] == "77":
            calls.append(kw)
            return answer.pop(0)
        return real(**kw)

    event.flow.effects.send_message = send
    for _ in range(3):
        event.tick(START - 1000 * MIN)
    assert len(calls) == 2 and not answer
    assert calls[0]["track_payload"]["_event_notice"]["key"] and calls[0]["track_payload"]["_provider_native"] == {"chat_id": ""}


def test_delayed_provider_write_is_rechecked(event, monkeypatch):
    event.join("77", "vk")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(START / 1000 - 3600, tz)

    monkeypatch.setattr(en, "datetime", Clock)
    notice, = en.event_notices(_facts(event.flow), business_id="a", now=Clock.now(UTC)).values()
    payload = {"peer_id": "77", "message": notice["text"]}
    check = partial(en.validate_approved_event_notice, event.flow.store, "t1", "a", "vk_messaging")
    context = {"key": notice["key"], "recipient": "77"}
    check(payload, context, decision=SimpleNamespace(action="event_series@v1", payload={"op": "pub_notices", "business_id": "a"}))
    for bad, ctx in (({**payload, "message": "x"}, context), ({**payload, "peer_id": "78"}, context), (payload, {**context, "key": "x"})):
        with pytest.raises(RuntimeError, match="event_notice_no_longer_eligible"):
            check(bad, ctx)
    event.run("pub_cancel_yes", event.slug)
    with pytest.raises(RuntimeError):
        check(payload, context)
