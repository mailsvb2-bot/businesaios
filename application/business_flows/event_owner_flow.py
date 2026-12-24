"""Owner flow: create/publish single- and multi-session online events (port of donor event_owner_flow).

Composes ``public_events`` (create/publish facts) with ``pub_event_sessions`` facts; picks the SMTP
notification connection from connection rows (selection only — nothing is sent here).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows import public_events as pe
from application.business_flows.event_wizard import normalize_session_join_url

MAX_SESSIONS = 31


@dataclass(frozen=True)
class SessionSpec:
    starts_at: datetime
    ends_at: datetime | None = None
    join_url: str | None = None
    provider: str | None = None


def notification_connection(connections: list[dict[str, Any]], *, requested: str | None, enabled: bool) -> str | None:
    if not enabled:
        return None
    rows = sorted((c for c in connections if c.get("platform") == "email" and c.get("type") == "email_smtp"
                   and c.get("status") == "active"), key=lambda c: (str(c.get("created_at", "")), str(c["id"])))
    if requested:
        hit = [c for c in rows if str(c["id"]) == str(requested)]
        if len(hit) != 1:
            raise ValueError("selected SMTP notification connection is not active")
        return str(hit[0]["id"])
    if len(rows) > 1:
        raise ValueError("multiple active SMTP connections require explicit selection")
    return str(rows[0]["id"]) if rows else None


def _session(s: SessionSpec) -> dict[str, Any]:
    join = normalize_session_join_url(s.join_url)
    start = pe._dt(s.starts_at)
    end = pe._dt(s.ends_at) if s.ends_at else None
    if end and end <= start:
        raise ValueError("session must end after it starts")
    return {"starts_at": start.isoformat(), "ends_at": end.isoformat() if end else None, "join_url": join,
            "provider_key": pe.provider_key(s.provider, join_url=join)}


def sessions_of(payloads: list[dict[str, Any]], event_id: str) -> list[dict[str, Any]]:
    return [dict(row) for row in pe.replay(payloads).sessions.get(event_id, ())]



def _sessions_fact(event_id: str, sessions: list[dict[str, Any]]) -> dict[str, Any]:
    if not sessions:
        raise ValueError("event must have at least one session")
    if len(sessions) > MAX_SESSIONS:
        raise ValueError("event has too many sessions")
    return {"step": "pub_event_sessions", "event_id": event_id, "sessions": sorted(sessions, key=lambda s: s["starts_at"])}


def _created(fact: dict[str, Any], *, notify: str | None) -> dict[str, Any]:
    return {**fact, "notification_connection_id": notify}


def create_and_publish(*, title: str, starts_at: datetime, timezone_name: str, now: datetime,
                       connections: list[dict[str, Any]], notify_requested: str | None = None,
                       notify: bool = True, **kw: Any) -> list[dict[str, Any]]:
    created = _created(pe.create_event(title=title, starts_at=starts_at, timezone_name=timezone_name, now=now, **kw),
                       notify=notification_connection(connections, requested=notify_requested, enabled=notify))
    return [created, pe.publish(pe.replay([created]), created["event_id"], now=now)]


def create_draft(*, title: str, timezone_name: str, sessions: list[SessionSpec], now: datetime,
                 connections: list[dict[str, Any]], notify_requested: str | None = None, notify: bool = True,
                 **kw: Any) -> list[dict[str, Any]]:
    if not sessions:
        raise ValueError("event must have at least one session")
    # Keep the event's metadata aligned with the earliest chronological session.
    ordered = sorted(sessions, key=lambda s: pe._dt(s.starts_at))
    specs = [_session(s) for s in ordered]
    first = ordered[0]
    created = _created(pe.create_event(title=title, starts_at=first.starts_at, timezone_name=timezone_name,
                                       join_url=first.join_url, provider=first.provider, now=now, **kw),
                       notify=notification_connection(connections, requested=notify_requested, enabled=notify))
    return [created, _sessions_fact(created["event_id"], specs)]


def append_session(payloads: list[dict[str, Any]], event_id: str, session: SessionSpec) -> dict[str, Any]:
    ev = pe.replay(payloads).events.get(event_id)
    if ev is None or ev.status != "draft":
        raise pe.EventUnavailable("event draft is no longer editable")
    return {**_sessions_fact(event_id, [*sessions_of(payloads, event_id), _session(session)]), "base_revision": ev.schedule_revision}


def publish_draft(payloads: list[dict[str, Any]], event_id: str, *, now: datetime) -> dict[str, Any]:
    return pe.publish(pe.replay(payloads), event_id, now=now)


def create_and_publish_multisession(*, now: datetime, **kw: Any) -> list[dict[str, Any]]:
    f = create_draft(now=now, **kw)
    return [*f, publish_draft(f, f[0]["event_id"], now=now)]


def join_ready(payloads: list[dict[str, Any]], event_id: str) -> bool:
    ss = sessions_of(payloads, event_id)
    ev = pe.replay(payloads).events.get(event_id)
    return all(s["join_url"] for s in ss) if ss else bool(ev and ev.join_url)


def registration_url(public_base_url: str, slug: str) -> str:
    base = normalize_session_join_url(public_base_url)
    if not base:
        raise ValueError("public_base_url required")
    return f"{base.rstrip('/')}/e/{slug}"


# --- sessions (port of donor event_sessions) ---


def configure_sessions(payloads: list[dict[str, Any]], event_id: str, sessions: list[SessionSpec], *, now: datetime,
                       reschedule_notifications: bool = False) -> dict[str, Any]:
    ev = pe.replay(payloads).events.get(event_id)
    if ev is None:
        raise ValueError("event_not_found")
    if any(pe._dt(s.starts_at) <= pe._dt(now) for s in sessions):
        raise ValueError("event session must start in the future")
    fact = _sessions_fact(event_id, [_session(s) for s in sessions])
    return {**fact, "base_revision": ev.schedule_revision, "reschedule_notifications": bool(reschedule_notifications)}


def _notice_hint() -> str:
    from config.env_flags import env_bool
    if env_bool("BAI_BUSINESS_AUTOMATION_ENABLED", False):
        return "Участники, подключившие напоминания, получат новое время автоматически."
    return "Плановые отправки выключены. Разослать новое время вручную — /event_notices"


def schedule_editor(history, ev, op, arg, *, now):
    """Owner edits the whole published schedule through the existing session fact."""
    rows = sessions_of(history, ev.event_id) or [dict(starts_at=ev.starts_at, ends_at=None,
                                                    join_url=ev.join_url, provider_key=ev.provider_key)]
    original = sorted(rows, key=lambda row: pe._dt(row["starts_at"]))
    if op == "pub_schedule":
        hint = (f"Ревизия расписания: {ev.schedule_revision}\n"
                f"/event_session_set {ev.slug} | {ev.schedule_revision} | номер | ГГГГ-ММ-ДД ЧЧ:ММ | минуты | https://комната или -\n"
                "Чтобы добавить встречу, укажите следующий номер. "
                f"Удалить встречу: /event_session_remove {ev.slug} | {ev.schedule_revision} | номер.\n"
                "Участники увидят обновлённое расписание. " + _notice_hint())
        return live_text(live_snapshot(history, ev.slug)) + "\n" + hint, None
    parts = [x.strip() for x in arg.split("|")]
    if len(parts) != (2 if op == "pub_session_remove" else 5) or parts[0] != str(ev.schedule_revision):
        raise ValueError("Расписание изменилось или неверен формат. Откройте актуальное расписание.")
    if any(row.get("provider_key") == pe.UCR_PROVIDER_KEY for row in rows):
        raise ValueError("Изменение управляемых конференций здесь недоступно.")
    if not parts[1].isascii() or not parts[1].isdigit() or len(parts[1]) > 2:
        raise ValueError("Укажите номер встречи.")
    pos = int(parts[1])
    if 1 <= pos <= len(rows) and pe._dt(rows[pos - 1]["starts_at"]) <= pe._dt(now):
        raise ValueError("Начавшуюся встречу нельзя изменять или удалять.")
    if op == "pub_session_remove":
        if not 1 <= pos <= len(rows) or len(rows) == 1:
            raise ValueError("Нельзя удалить последнюю или отсутствующую встречу.")
        rows.pop(pos - 1)
    else:
        if not 1 <= pos <= len(rows) + 1 or not parts[3].isascii() or not parts[3].isdigit() or len(parts[3]) > 4:
            raise ValueError("Укажите существующий или следующий номер и длительность 1–1440 мин.")
        minutes = int(parts[3])
        if not 1 <= minutes <= 1440:
            raise ValueError("Длительность 1–1440 мин.")
        local = datetime.strptime(parts[2], "%Y-%m-%d %H:%M")
        zone = ZoneInfo(ev.timezone)
        start = local.replace(tzinfo=zone).astimezone(UTC)
        if start.astimezone(zone).replace(tzinfo=None) != local or local.replace(tzinfo=zone, fold=0).utcoffset() != local.replace(tzinfo=zone, fold=1).utcoffset():
            raise ValueError("Неоднозначное местное время. Выберите другую минуту.")
        item = _session(SessionSpec(start, start + timedelta(minutes=minutes), None if parts[4] == "-" else parts[4]))
        rows[pos - 1:pos] = [item]
    ordered = sorted(rows, key=lambda row: pe._dt(row["starts_at"]))
    for previous, following in zip(ordered, ordered[1:], strict=False):
        end = pe._dt(previous["ends_at"]) if previous.get("ends_at") else pe._dt(previous["starts_at"]) + timedelta(hours=2)
        if end > pe._dt(following["starts_at"]):
            raise ValueError("Встречи пересекаются.")
    change = configure_sessions(history, ev.event_id, [SessionSpec(pe._dt(row["starts_at"]),
        pe._dt(row["ends_at"]) if row.get("ends_at") else None, row.get("join_url"), row.get("provider_key")) for row in ordered], now=now,
        reschedule_notifications=[r["starts_at"] for r in ordered] != [r["starts_at"] for r in original])
    return (f"Расписание сохранено (ревизия {ev.schedule_revision + 1}). "
            "Регистрации сохранены. " + (_notice_hint() if change["reschedule_notifications"] else ""), change)


def warmup_window(sessions: list[dict[str, Any]], *, timezone_name: str, now: datetime) -> int:
    """Max warmup days = calendar days (event tz) until the first session."""
    if not sessions:
        raise ValueError("event sessions are required")
    z = ZoneInfo(timezone_name)
    first = min(pe._dt(s["starts_at"]) for s in sessions).astimezone(z).date()
    return max((first - pe._dt(now).astimezone(z).date()).days, 0)


def validate_warmup_days(requested: object, *, max_days: int) -> int:
    if isinstance(requested, bool) or not isinstance(requested, int):
        raise ValueError("warmup days must be an integer")
    if requested < 0:
        raise ValueError("warmup days must not be negative")
    if requested > max_days:
        raise ValueError("warmup days exceed the time remaining before the event")
    return requested


def select_for_join(sessions: list[dict[str, Any]], *, position: int | None = None, now: datetime,
                    default_hours: int = 2) -> dict[str, Any]:
    """Exact position (1-based) for reminder links; otherwise current/next session, else the last."""
    if not sessions:
        raise ValueError("event sessions are required")
    if position is not None:
        if isinstance(position, bool) or not isinstance(position, int) or position < 1:
            raise ValueError("position must be a positive integer")
        if position > len(sessions):
            raise LookupError("event session was not found")
        return sessions[position - 1]
    cur = pe._dt(now)
    for s in sessions:
        end = pe._dt(s["ends_at"]) if s.get("ends_at") else pe._dt(s["starts_at"]) + timedelta(hours=default_hours)
        if cur < end:
            return s
    return sessions[-1]


def set_session_join(payloads: list[dict[str, Any]], event_id: str, position: int, join_url: str,
                     provider: str | None = None) -> dict[str, Any]:
    ss = sessions_of(payloads, event_id)
    if not 1 <= position <= len(ss):
        raise LookupError("event session was not found")
    join = normalize_session_join_url(join_url)
    if not join:
        raise ValueError("join_url required")
    ss[position - 1] = {**ss[position - 1], "join_url": join, "provider_key": pe.provider_key(provider, join_url=join)}
    return {**_sessions_fact(event_id, ss), "base_revision": pe.replay(payloads).events[event_id].schedule_revision}


def live_snapshot(payloads: list[dict[str, Any]], slug: str) -> dict[str, Any]:
    """Owner's exact room links for every session (donor cockpit_events.resolve_event_live_snapshot)."""
    ev = pe.by_slug(pe.replay(payloads), slug)
    zone = ZoneInfo(ev.timezone)
    ss = sessions_of(payloads, ev.event_id) or [{"starts_at": ev.starts_at, "join_url": ev.join_url,
                                                 "provider_key": ev.provider_key}]
    rows = [{"position": i, "local_start": pe._dt(s["starts_at"]).astimezone(zone).strftime("%d.%m.%Y %H:%M"),
             "local_end": pe._dt(s["ends_at"]).astimezone(zone).strftime("%d.%m.%Y %H:%M") if s.get("ends_at") else None,
             "provider_key": s.get("provider_key") or "pending", "join_url": s.get("join_url"),
             "join_ready": bool(s.get("join_url"))} for i, s in enumerate(ss, 1)]
    return {"event_id": ev.event_id, "title": ev.title, "status": ev.status, "timezone": ev.timezone, "sessions": rows}


def live_text(snap: dict[str, Any]) -> str:
    rows = [f"{s['position']}. {s['local_start']}" + (f" — {s['local_end']}" if s.get("local_end") else "") + f" · {s['provider_key']} · "
            + (s["join_url"] if s["join_ready"] else "ссылка не задана") for s in snap["sessions"]]
    return f"🔴 {snap['title']} ({snap['status']}, {snap['timezone']})\n" + "\n".join(rows)


def participant_offer_text(event):
    return f"Предложение · {event.title}\n{event.offer_url}"


def validate_approved_participant_room(store, tenant, business, provider, payload, context, *, decision=None):
    """Rebuild the participant's room or requested offer before every delayed send."""
    from application.business_autonomy.provider_messaging_binding import PRIVATE_EVENT_RECIPIENTS, line_text_message
    from application.business_flows.projection import flow_payloads
    from application.organization.registry import active_businesses
    from contracts.messaging_channels import private_event_recipient
    from crm.customer_registry import CustomerRegistry

    try:
        channel = "telegram" if provider == "telegram_bot" else provider.removesuffix("_messaging")
        peer, account, customer = context["recipient"], context["account"], context["customer_id"]
        history = flow_payloads(store, tenant_id=tenant, event_type="event_series@v1")
        board = pe.replay(history)
        reg = board.registrations[context["registration_id"]]
        event = board.events[reg.event_id]
        offer = "offer_stamp" in context
        legacy = channel in {"telegram", "vk", "max"}
        expected_fields = {"recipient", "account", "customer_id", "registration_id"} | ({"offer_stamp"} if offer else {"schedule_revision"})
        recipient_key = {**PRIVATE_EVENT_RECIPIENTS, "telegram": "chat_id", "vk": "peer_id", "max": "user_id"}[channel]
        registered_by = f"{channel}:{peer}" if legacy else pe.verified_registration_subject(channel, business, account, peer)
        if (set(context) != expected_fields
                or not business or business not in dict(active_businesses(store, tenant_id=tenant))
                or event.business_id != business or event.status != "published"
                or reg.status != "registered" or not customer or not reg.customer_id or (not legacy and reg.customer_id != customer)
                or reg.registered_by != registered_by
                or not account or payload["provider_account_id"] != account
                or not peer or payload[recipient_key] != private_event_recipient(channel, peer, account) or payload.get("attachments")
                or channel == "max" and payload.get("chat_id")
                or CustomerRegistry.active_identity_owner(store, tenant_id=tenant, business_id=business,
                    channel=channel, external_subject=peer, provider_account_id=account) != customer):
            raise RuntimeError("event_participant_room_no_longer_eligible")
        if offer:
            if not event.offer_url or context["offer_stamp"] != event.offer_stamp:
                raise RuntimeError("event_participant_room_no_longer_eligible")
            op, arg, expected = "pub_offer", f"{event.slug}|{event.offer_stamp}", participant_offer_text(event)
        else:
            if context["schedule_revision"] != event.schedule_revision or pe.is_managed(event) or not join_ready(history, event.event_id):
                raise RuntimeError("event_participant_room_no_longer_eligible")
            op, arg, expected = "pub_room", event.slug, live_text(live_snapshot(history, event.slug))
        if (line_text_message(payload) if channel == "line" else str(payload.get("text") or payload.get("message") or "")) != expected:
            raise RuntimeError("event_participant_room_no_longer_eligible")
        if decision is not None:
            signed = decision.payload
            if (decision.action != "event_series@v1" or signed["op"] != op or "|".join(part.strip() for part in signed["arg"].split("|")) != arg
                    or signed["user_id"] != peer or signed["channel"] != channel
                    or signed["business_id"] != business or signed["provider_account_id"] != account):
                raise RuntimeError("event_participant_room_decision_mismatch")
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        raise RuntimeError("event_participant_room_no_longer_eligible") from exc


def owner_screen(history, ev, funnel):
    groups = "\n".join(f"{i}. {label} — {n}, с согласием — {count}, канал подтверждён — {linked}"
                       for i, (label, n, count, linked) in enumerate(funnel.audiences, 1))
    text = (live_text(live_snapshot(history, ev.slug)) +
            f"\nРегистраций — {funnel.registered}. Переходов — {funnel.join_clicked}. "
            f"Запросов предложения — {funnel.offer_clicked}. Оплат — {funnel.paid}."
            f"\nПредложение — {ev.offer_url or 'не задано'}\n/event_offer_set {ev.slug} | https://ссылка или -"
            f"\nБез оплаты по данным регистрации\n{groups}\n/event_message {ev.slug} | номер группы | текст"
            f"\nОтметить оплату участника — /event_paid {ev.slug} | номер платежа из /pay\n/event_limits {ev.slug}\n/event_room_set {ev.slug} | https://адрес-комнаты\n/event_register {ev.slug} | имя | email")
    if ev.business_id and ev.kind == "webinar" and ev.status == "published":
        text += "\nДля регистрации через сайт откройте в кабинете «Страница мероприятия» → «Мои мероприятия»."
    return text, [[("Расписание и комнаты", f"pev:schedule:{ev.slug}"), ("Настройки рассылок", f"pev:limits:{ev.slug}")],
                  [("Отменить событие", f"pev:cancel:{ev.slug}"), ("События", "cp:section:events")]]
