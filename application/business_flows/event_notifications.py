"""Event notification copy and reschedule notice (donor ``application/event_notifications``).

Pure rendering and selection only. Public events: ``event_notices`` derives reminders and schedule changes from
``event_series@v1`` facts; the handler records one ``event_notice`` fact per attempt. Bookings: delivery stays with the bookings handler: reminders are derived from
``bookings@v1`` facts (``bookings.due_reminders``) and each delivery records its own idempotent
``reminder_sent`` fact keyed (slot, offset, revision) - the replacement for the donor outbox keys.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows.bookings import REMINDER_KIND, Slot
from application.business_flows.projection import stable_id

KINDS = ("registration_confirmed", "24h", "3h", "15m")


def local_label(slot: Slot, tz: str = "Europe/Moscow") -> str:
    """Donor ``_session_local_start_label``: dd.mm.YYYY HH:MM in the business timezone."""
    return datetime.fromtimestamp(slot.starts_at_ms / 1000, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")


def render(kind: str, slot: Slot, *, name: str = "", tz: str = "Europe/Moscow") -> tuple[str, str]:
    """(subject, body) per donor ``_render``; the personal join URL becomes the /my_bookings command."""
    who = name.strip() or "Здравствуйте"
    when = local_label(slot, tz)
    join = "Ваши записи: /my_bookings"
    if kind == "registration_confirmed":
        return (
            f"Вы зарегистрированы: {slot.title}",
            f"{who}, регистрация подтверждена.\n\n{slot.title}\n{when}\n\n{join}",
        )
    day = f"День {slot.position} из {slot.session_count}.\n" if slot.session_count > 1 else ""
    if kind == "24h":
        return f"Скоро: {slot.title}", f"{who}, напоминаем о мероприятии.\n\n{slot.title}\n{day}{when}\n\n{join}"
    if kind in {"3h", "15m"}:
        period = "3 часа" if kind == "3h" else "15 минут"
        return f"Через {period}: {slot.title}", f"{who}, {day.lower()}начинаем примерно через {period}.\n\n{join}"
    raise ValueError("unsupported event notification kind")


def reminder_text(slot: Slot, minutes: int, *, name: str = "", tz: str = "Europe/Moscow") -> str:
    subject, body = render(REMINDER_KIND[minutes], slot, name=name, tz=tz)
    return f"⏰ {subject}\n{body}"


def rescheduled_text(slot: Slot, previous_ms: int, tz: str = "Europe/Moscow") -> str:
    old = datetime.fromtimestamp(previous_ms / 1000, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")
    return (
        f"🔁 Время изменено: {slot.title}\nБыло: {old}\nСтало: {local_label(slot, tz)}\n\n"
        "Напоминания перенесены на новое время. Отменить: /my_bookings"
    )


def schedule_change_text(old: Slot, new: Slot, tz: str = "Europe/Moscow") -> str:
    if old.starts_at_ms != new.starts_at_ms:
        return rescheduled_text(new, old.starts_at_ms, tz) + f"\nДлительность: {new.duration_min} мин."
    return (f"✏️ Условия записи изменены.\nБыло: {old.title} ({old.duration_min} мин)\n"
            f"Стало: {new.title} ({new.duration_min} мин)\nВремя: {local_label(new, tz)}. "
            "Посмотреть или отменить запись: /my_bookings")


EVENT_OFFSETS_MIN = {15: "Скоро начинаем", 180: "Сегодня", 1440: "Напоминание"}  # closest offset wins


def _event_text(ev: Any, rows: list[dict[str, Any]], head: str, chosen: list[int]) -> str:
    zone = ZoneInfo(ev.timezone)
    days = [("" if len(rows) == 1 else f"День {i + 1} из {len(rows)} · ")
            + datetime.fromisoformat(rows[i]["starts_at"]).astimezone(zone).strftime("%d.%m.%Y %H:%M") + f" ({ev.timezone})" for i in chosen]
    return f"{head} · {ev.title}\n" + "\n".join(days) + f"\nВойти — /event_room {ev.slug}\nОтменить регистрацию — /event_leave {ev.slug}"


def event_notices(payloads: list[dict[str, Any]], *, business_id: str, now: datetime) -> dict[str, dict[str, Any]]:
    """Organizational messages due now for people who registered and connected this exact messenger themselves.

    A reminder key holds the session start, so a moved session is reminded of again and a changed room link is not.
    A schedule change is announced once, only for changes saved with ``reschedule_notifications``, to people who had
    connected the messenger before the change."""
    from application.business_flows import event_channels as ec
    from application.business_flows import public_events as pe
    from application.business_flows.event_series import expand

    history, now, out = expand(payloads), now.astimezone(UTC), {}
    board, linked = pe.replay(history), ec.channels(history)
    connected = {(p.get("registration_id"), p.get("platform")): i for i, p in enumerate(history) if p.get("step") == "channel_verified"}
    revisions, moved = dict.fromkeys(board.events, 0), {}
    for i, p in enumerate(history):  # the same revision rule as the event projection
        eid = p.get("event_id")
        if p.get("step") in {"pub_event_join", "pub_event_sessions"} and eid in revisions and p.get("base_revision", revisions[eid]) == revisions[eid]:
            revisions[eid] += 1
            if p.get("reschedule_notifications") is True:
                moved[eid] = i
    for (rid, customer, channel), peer in sorted(linked.items()):
        reg = board.registrations.get(rid)
        ev = board.events.get(reg.event_id) if reg else None
        if not ev or reg.status != "registered" or reg.customer_id != customer or ev.status != "published" or ev.business_id != business_id:
            continue
        rows = board.sessions.get(ev.event_id) or [{"starts_at": ev.starts_at}]
        ahead = [i for i, row in enumerate(rows) if pe._dt(row["starts_at"]) > now]
        found = []
        if ahead and moved.get(ev.event_id, -1) > connected.get((rid, channel), len(history)):
            found.append(("moved", [row["starts_at"] for row in rows], _event_text(ev, rows, "🔁 Расписание изменено", ahead)))
        for i in ahead:
            left = pe._dt(rows[i]["starts_at"]) - now
            minutes = next((m for m in sorted(EVENT_OFFSETS_MIN) if left <= timedelta(minutes=m)), None)
            if minutes:
                found.append((f"{minutes}m", rows[i]["starts_at"], _event_text(ev, rows, "⏰ " + EVENT_OFFSETS_MIN[minutes], [i])))
        for kind, subject, text in found:
            key = stable_id("evn", rid, channel, peer, kind, subject)
            out[key] = {"key": key, "event_id": ev.event_id, "registration_id": rid, "kind": kind, "channel": channel, "recipient": peer, "text": text}
    return out


def due_event_notices(payloads: list[dict[str, Any]], *, business_id: str, now: datetime) -> list[dict[str, Any]]:
    seen = {p.get("key") for p in payloads if p.get("step") == "event_notice"}
    return [n for key, n in event_notices(payloads, business_id=business_id, now=now).items() if key not in seen]


def validate_approved_event_notice(store, tenant, business, provider, payload, context, *, decision=None):
    """The same notice must still be due, word for word, right before a delayed provider write."""
    from application.business_flows.projection import flow_payloads

    try:
        channel, coordinate, field = {"vk_messaging": ("vk", "peer_id", "message"), "max_messaging": ("max", "user_id", "text")}[provider]
        history = flow_payloads(store, tenant_id=tenant, event_type="event_series@v1", business_id=business)
        notice = event_notices(history, business_id=business, now=datetime.now(UTC))[context["key"]]
        if (not business or notice["channel"] != channel or notice["recipient"] != context["recipient"] or payload[coordinate] != notice["recipient"]
                or payload[field] != notice["text"] or payload.get("chat_id") or payload.get("attachments")):
            raise ValueError("event_notice_changed")
        if decision is not None and (decision.action != "event_series@v1" or decision.payload["op"] != "pub_notices" or decision.payload["business_id"] != business):
            raise ValueError("event_notice_decision_mismatch")
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        raise RuntimeError("event_notice_no_longer_eligible") from exc


__all__ = ["KINDS", "due_event_notices", "event_notices", "validate_approved_event_notice", "local_label", "reminder_text", "render", "rescheduled_text"]
