"""Event notification copy and reschedule notice (donor ``application/event_notifications``).

Read-only rendering, delivery binding and approval eligibility. Dispatch stays with the bookings handler: reminders are derived from
``bookings@v1`` facts (``bookings.due_reminders``) and each delivery records its own idempotent
``reminder_sent`` fact keyed (slot, offset, revision) - the replacement for the donor outbox keys.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from application.business_autonomy.provider_messaging_binding import PRIVATE_CUSTOMER_REPLY_RECIPIENTS
from application.business_flows import bookings as bk
from application.business_flows import projection
from contracts.messaging_channels import private_event_recipient

KINDS = ("registration_confirmed", "24h", "3h", "15m")


def local_label(slot: bk.Slot, tz: str = "Europe/Moscow") -> str:
    """Donor ``_session_local_start_label``: dd.mm.YYYY HH:MM in the business timezone."""
    return datetime.fromtimestamp(slot.starts_at_ms / 1000, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")


def render(kind: str, slot: bk.Slot, *, name: str = "", tz: str = "Europe/Moscow") -> tuple[str, str]:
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


def reminder_text(slot: bk.Slot, minutes: int, *, name: str = "", tz: str = "Europe/Moscow") -> str:
    subject, body = render(bk.REMINDER_KIND[minutes], slot, name=name, tz=tz)
    return f"⏰ {subject}\n{body}"


def rescheduled_text(slot: bk.Slot, previous_ms: int, tz: str = "Europe/Moscow") -> str:
    old = datetime.fromtimestamp(previous_ms / 1000, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M")
    return (
        f"🔁 Время изменено: {slot.title}\nБыло: {old}\nСтало: {local_label(slot, tz)}\n\n"
        "Напоминания перенесены на новое время. Отменить: /my_bookings"
    )


def schedule_change_text(old: bk.Slot, new: bk.Slot, tz: str = "Europe/Moscow") -> str:
    if old.starts_at_ms != new.starts_at_ms:
        return rescheduled_text(new, old.starts_at_ms, tz) + f"\nДлительность: {new.duration_min} мин."
    return (f"✏️ Условия записи изменены.\nБыло: {old.title} ({old.duration_min} мин)\n"
            f"Стало: {new.title} ({new.duration_min} мин)\nВремя: {local_label(new, tz)}. "
            "Посмотреть или отменить запись: /my_bookings")


def booking_message_identity(tenant_id, business_id, provider, account, context):
    """Same durable identity for approval deduplication and receipt recovery."""
    return hashlib.sha256(json.dumps([tenant_id, business_id, provider, account or "", context], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def native_reminder_job(slot, minutes, tenant_id, business_id):
    route = bk.booking_native_route(slot.customer_id)
    if route is None:
        return None
    channel, account, recipient = route
    provider = channel + "_messaging"
    context = dict(slot_id=slot.slot_id, customer_id=slot.customer_id, revision=slot.revision, minutes=minutes, recipient=recipient)
    job_id = f"provider-sync-{provider}-{booking_message_identity(tenant_id, business_id, provider, account, context)[:32]}"
    return provider, job_id, context


def accepted_reminder_receipt(row, *, tenant_id, business_id, provider, job_id):
    parsed = row.get("parsed_response")
    ref = str(parsed.get("resource_id") or "").strip() if isinstance(parsed, dict) else ""
    return ref if (row.get("queue_job_id") == job_id and row.get("tenant_id") == tenant_id and row.get("business_id") == business_id
                   and row.get("provider_key") == provider and row.get("operation") == "message_send" and row.get("mode") == "live"
                   and row.get("status") == "live_executed" and row.get("accepted") is True and ref and ref != job_id) else None


def linked_delivery_routes(facts, slot, *, scoped):
    """Existing verification links are the only alternate reminder coordinates."""
    from application.business_flows import event_channels

    for (sid, owner, channel), subject in sorted(event_channels.channels(facts).items()):
        if (sid, owner) != (slot.slot_id, slot.customer_id) or channel not in {"vk", "max"} or subject == owner or owner.startswith("cp:") or (bk.booking_native_route(owner) and not scoped):
            continue
        if (route := bk.booking_native_route(subject)) and route[0] == channel and scoped:
            yield route
        elif not route and subject.count(":") < 2:
            yield channel, "", subject.removeprefix(channel + ":")



def validate_approved_reminder(store, tenant_id, business_id, provider, payload, context, *, notice=False):
    """Recheck the current booking and verified recipient immediately before external delivery."""
    kind = "booking_notice" if notice else "booking_reminder"
    try:
        facts = projection.bookings_facts(projection.flow_payloads(store, tenant_id=tenant_id, event_type="bookings@v1"), business_id=business_id)
        slot = bk.replay(facts)[context["slot_id"]]
        channel=provider.removesuffix("_messaging")
        coordinate={**PRIVATE_CUSTOMER_REPLY_RECIPIENTS,"vk":"peer_id","max":"user_id"}[channel]
        recipient, revision, owner = context["recipient"], context["revision"], context["customer_id"]
        route = (channel, str(payload.get("provider_account_id") or ""), recipient)
        now = int(time.time()*1000)
        if slot.slot_id in bk.inactive_imported_booking_routes(facts, store, tenant_id, business_id, now) or slot.revision != revision or payload.get(coordinate) != private_event_recipient(channel,recipient,route[1]) or payload.get("chat_id") or not business_id or (route[1] and not projection.bookings_business_scope_required()):
            raise ValueError("stale booking message")
        linked = route in linked_delivery_routes(facts, slot, scoped=projection.bookings_business_scope_required())
        primary = bk.booking_native_route(owner) == route
        if channel in PRIVATE_CUSTOMER_REPLY_RECIPIENTS and (not primary or not bk.private_booking_active(store,tenant_id,business_id,owner)): raise ValueError("booking_private_identity_changed")
        if notice:
            states = {"booked": ("booked", owner), "booking_cancelled": ("open", ""), "slot_rescheduled": ("booked", owner), "slot_edited": ("booked", owner)}
            if now < slot.starts_at_ms and states[context["step"]] == (slot.status, slot.customer_id) and (primary or route[1] and linked and context["step"] in {"slot_rescheduled", "slot_edited"}):
                return
        elif slot.status == "booked" and slot.customer_id == owner:
            minutes = context["minutes"]
            if minutes in bk.REMINDER_KIND and slot.starts_at_ms-minutes*60_000 <= now < slot.starts_at_ms and (primary or linked):
                return
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        pass
    raise RuntimeError(kind+"_no_longer_eligible")


def participant_delivery_target(body, customer_id, *, notice=None):
    """Resolve an exact booking recipient and metadata without sending or choosing another route."""
    route = bk.booking_native_route(customer_id)
    if route and not (projection.bookings_business_scope_required() and body.get("business_id")):
        raise ValueError("booking_native_scope_required")
    if not route and customer_id.startswith(("vk:", "max:", "cp:", "private:")):
        raise ValueError("booking_recipient_unverified")
    return ({**body, "callback_query_id": None, "channel_policy": None, "_booking_notice": notice, "_booking_plain":False,"_booking_customer_key":customer_id,
             **({"channel": route[0], "provider_account_id": route[1], "_booking_native": True} if route else {})}, route[2] if route else customer_id)


def booking_reminder_review(store, tenant_id, business_id, slots, facts, *, now_ms, read_history):
    """Bounded primary-route status from existing facts/history, never dispatch or infer delivery."""
    from application.business_autonomy.provider_delivery_truth import provider_approval_completion_truth

    slots = [slot for slot in slots if slot.status == "booked" and slot.starts_at_ms > now_ms]
    if not slots:
        return []
    blocked = bk.inactive_imported_booking_routes(facts, store, tenant_id, business_id, now_ms, slot_ids={s.slot_id for s in slots})
    recorded = {(p["slot_id"], p["customer_id"], p["revision"], p["minutes"]) for p in facts
                if p.get("step") == "reminder_sent" and all(isinstance(p.get(k), str) for k in ("slot_id", "customer_id"))
                and all(type(p.get(k)) is int for k in ("revision", "minutes"))}
    rows, jobs = [], {}
    for slot in slots:
        route = bk.booking_native_route(slot.customer_id)
        available = bool(slot.customer_id and slot.slot_id not in blocked and (route or not slot.customer_id.startswith(("vk:", "max:", "cp:", "private:"))))
        offsets = []
        rows.append({"slot_id": slot.slot_id, "revision": slot.revision, "channel": route[0] if route else "telegram" if available else None,
                     "route_available": available, "offsets": offsets})
        for minutes, _ in bk.REMINDER_OFFSETS_MIN:
            due = slot.starts_at_ms - minutes * 60_000
            status = "route_unavailable" if not available else "future" if due > now_ms else "local_recorded" if (
                slot.slot_id, slot.customer_id, slot.revision, minutes) in recorded else "unconfirmed"
            row = {"minutes": minutes, "due_at_ms": due, "status": status}
            offsets.append(row)
            if available and route and due <= now_ms:
                provider, job_id, _ = native_reminder_job(slot, minutes, tenant_id, business_id)
                jobs.setdefault(provider, {})[job_id] = row
    for provider, pending in jobs.items():
        try:
            history = read_history(tenant_id=tenant_id, business_id=business_id, provider_key=provider, queue_job_ids=tuple(pending))
            if not isinstance(history, dict):
                raise ValueError("reminder_history_invalid")
        except (RuntimeError, OSError, TypeError, ValueError, AttributeError):
            for row in pending.values():
                if row["status"] == "unconfirmed":
                    row["status"] = "history_unavailable"
            continue
        for job_id, row in pending.items():
            receipt = history.get(job_id)
            parsed = receipt.get("parsed_response") if isinstance(receipt, dict) else None
            if (isinstance(parsed, dict) and isinstance(parsed.get("resource_id"), str)
                    and accepted_reminder_receipt(receipt, tenant_id=tenant_id, business_id=business_id, provider=provider, job_id=job_id)):
                row["status"] = "provider_accepted"
                try:
                    if provider_approval_completion_truth(provider_key=provider, result=receipt)[0]:
                        row["status"] = "delivery_verified"
                except (TypeError, ValueError):
                    pass
    return rows


__all__ = ["KINDS", "local_label", "reminder_text", "render", "rescheduled_text"]
