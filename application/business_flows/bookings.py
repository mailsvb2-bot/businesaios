"""Event bookings: owner opens slots, participants book/cancel, reminder plan.

Projection over bookings@v1 facts; delivery stays with the provider queue.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from application.business_autonomy.provider_messaging_binding import PRIVATE_CUSTOMER_REPLY_RECIPIENTS
from application.business_flows import projection
from contracts.messaging_channels import private_event_recipient

stable_id = projection.stable_id
# Donor event_notifications offsets: 24h / 3h / 15m before each session.
REMINDER_OFFSETS_MIN: tuple[tuple[int, str], ...] = ((24 * 60, "за 24 часа"), (3 * 60, "за 3 часа"), (15, "за 15 минут"))
REMINDER_KIND = {24 * 60: "24h", 3 * 60: "3h", 15: "15m"}
MAX_SESSIONS = 14
MAX_DURATION_MIN = 8 * 60


@dataclass(frozen=True)
class Slot:
    slot_id: str
    title: str
    starts_at_ms: int
    duration_min: int
    status: str = "open"  # open | booked | closed
    customer_id: str = ""
    revision: int = 0  # changes with the booking or schedule; old reminders are void
    series_id: str = ""
    position: int = 1
    session_count: int = 1


# Version new facts rather than reinterpreting historical appointments. Older
# facts retain their original same-start rule; new claims use full intervals.
INTERVAL_CONTRACT = 2
TERMS_CONTRACT = 1


def _overlaps(a: Slot, b: Slot) -> bool:
    return (a.starts_at_ms < b.starts_at_ms + b.duration_min * 60_000
            and b.starts_at_ms < a.starts_at_ms + a.duration_min * 60_000)

def _customer_interval_conflict(slots: dict[str, Slot], candidate: Slot) -> bool:
    return any(s.slot_id != candidate.slot_id and s.status == "booked"
               and s.customer_id == candidate.customer_id and _overlaps(s, candidate)
               for s in slots.values())

def validate_imported_calendar(slots: dict[str, Slot], affected: set[str]) -> None:
    """Check only newly imported active appointments against the final calendar.

    Old unrelated overlaps are not reinterpreted. A newly activated appointment
    must satisfy the same interval invariant as booking through the live owner.
    """
    for sid in affected:
        slot = slots.get(sid)
        if slot and slot.status == "booked" and _customer_interval_conflict(slots, slot):
            raise ValueError("donor booking interval conflict: customer already has an overlapping appointment")


def validate_schedule_changes(slots: dict[str, Slot], changes: list[dict[str, Any]]) -> None:
    """Check the final schedule atomically, not intermediate series positions.

    Only affected time windows are checked, so an unrelated historical overlap
    cannot block editing another event. Each edit also binds its prior terms.
    """
    projected = dict(slots)
    touched = set()
    for change in changes:
        sid, step = change.get("slot_id"), change.get("step")
        before = slots.get(sid)
        if before is None or before.status == "closed":
            raise ValueError("slot_not_found")
        if step == "slot_edited" and change.get("interval_contract") == INTERVAL_CONTRACT and (
                change.get("expected_revision") != before.revision
                or change.get("expected_duration_min") != before.duration_min
                or change.get("expected_title") != before.title
                or change.get("expected_starts_at_ms") != before.starts_at_ms):
            raise ValueError("slot_terms_changed")
        if step == "slot_edited" and change.get("terms_contract") == TERMS_CONTRACT and (
                change.get("revision") != before.revision + (before.status == "booked")
                or (change.get("title") or before.title, change.get("duration_min") or before.duration_min) ==
                (before.title, before.duration_min)):
            raise ValueError("slot_terms_changed")
        current = projected[sid]
        if step == "slot_edited":
            after = replace(current, duration_min=int(change.get("duration_min") or current.duration_min))
        elif step == "slot_rescheduled":
            after = replace(current, starts_at_ms=int(change["starts_at_ms"]))
        else:
            continue
        projected[sid] = after
        if (after.starts_at_ms, after.duration_min) != (before.starts_at_ms, before.duration_min):
            touched.add(sid)
    if any(projected[sid].status == "booked" and _customer_interval_conflict(projected, projected[sid])
           for sid in touched):
        raise ValueError("booking_time_conflict")


def booking_error(exc: ValueError, *, owner: bool = False) -> str:
    if str(exc) == "slot_terms_unchanged":
        return "Условия записи не изменились."
    if str(exc) != "booking_time_conflict":
        return str(exc)
    return ("У клиента уже есть пересекающаяся запись. Расписание не изменено." if owner
            else "У Вас уже есть запись, которая пересекается с этим временем.")

def edit_readback_matches(slots: dict[str, Slot], change: dict[str, Any]) -> bool:
    slot = slots.get(change["slot_id"])
    return bool(slot and (slot.title, slot.duration_min) == (
        change["title"] or change["expected_title"], change["duration_min"] or change["expected_duration_min"])
        and (change.get("terms_contract") != TERMS_CONTRACT or slot.revision == change["revision"]))


def _expand(payloads: list[dict[str, Any]], slots):
    for index, p in enumerate(payloads):
        step = p.get("step")
        entries = [dict(x, step="slot_opened") for x in p.get("sessions") or []] if step == "sessions_opened" else (
            list(p.get("changes") or []) if step == "series_rescheduled" else [p])
        if step in {"slot_rescheduled", "series_rescheduled"} and any(
            not (cur := slots.get(x.get("slot_id"))) or cur.status == "closed" or x.get("expected_revision", cur.revision) != cur.revision
            or (x.get("step") == "slot_rescheduled" and (x.get("revision") != cur.revision + 1 or x.get("previous_starts_at_ms", cur.starts_at_ms) != cur.starts_at_ms))
            for x in entries):
            continue
        if any(x.get("terms_contract") == TERMS_CONTRACT and (
                p.get("interval_contract") != INTERVAL_CONTRACT or x.get("interval_contract") != INTERVAL_CONTRACT
                or x.get("step") != "slot_edited") for x in entries):
            continue
        if step in {"slot_edited", "slot_rescheduled", "series_rescheduled"} and p.get("interval_contract") == INTERVAL_CONTRACT:
            try:
                validate_schedule_changes(slots, entries)
            except (ValueError, KeyError, TypeError):
                continue
        yield from ((index, entry) for entry in entries)


def replay(payloads: list[dict[str, Any]], *, ended: set[int] | None = None,
           reminders: set[tuple[str, int, int]] | None = None,
           changes: list[tuple[int, str, Slot, Slot]] | None = None) -> dict[str, Slot]:
    slots: dict[str, Slot] = {}
    for index, p in _expand(payloads, slots):
        sid, step = str(p.get("slot_id") or ""), str(p.get("step") or "")
        cur = slots.get(sid)
        guard=p.get("owner_open_guard")
        if guard is not None and (cur is None or cur.status!="open" or (cur.title,cur.starts_at_ms,cur.duration_min,cur.revision)!=(guard.get("title"),guard.get("starts_at_ms"),guard.get("duration_min"),guard.get("revision"))):
            continue
        if reminders is not None:
            if step in {"booking_cancelled", "slot_closed"} and p.get("revision") is None:
                reminders.difference_update(key for key in list(reminders) if key[0] == sid)
            elif step == "reminder_sent":
                reminders.add((sid, int(p.get("minutes") or 0), int(p.get("revision") or 0)))
        if step == "slot_opened" and cur is None:
            slots[sid] = Slot(sid, str(p.get("title") or ""), int(p.get("starts_at_ms") or 0),
                int(p.get("duration_min") or 0), series_id=str(p.get("series_id") or ""),
                position=int(p.get("position") or 1), session_count=int(p.get("session_count") or 1))
        elif cur is not None:
            revision = p.get("revision")
            if step == "booked":
                customer = str(p.get("customer_id") or "")
                conflict = (_customer_interval_conflict(slots, replace(cur, customer_id=customer))
                            if p.get("interval_contract") == INTERVAL_CONTRACT else
                            any(other.slot_id != sid and other.status == "booked" and other.customer_id == customer
                                and other.starts_at_ms == cur.starts_at_ms for other in slots.values()))
                if (revision is None and p.get("interval_contract") != INTERVAL_CONTRACT) or (customer and cur.status == "open" and revision == cur.revision + 1 and not conflict):
                    slots[sid] = replace(cur, status="booked", customer_id=customer, revision=max(cur.revision, int(revision or 0)))
            elif step == "booking_customer_linked" and cur.status == "booked" and cur.customer_id.startswith("cp:") and cur.customer_id == p.get("expected_customer_id") and p.get("import_ref") and p.get("crm_customer_id"):
                slots[sid] = replace(cur, customer_id=str(p["customer_id"]))
            elif step == "booking_cancelled" and (revision is None or cur.status == "booked" and cur.revision == revision and cur.customer_id == p.get("customer_id")):
                slots[sid] = replace(cur, status="open", customer_id="")
                if ended is not None:
                    ended.add(index)
            elif step == "slot_rescheduled":
                slots[sid] = replace(cur, starts_at_ms=int(p.get("starts_at_ms") or 0), revision=int(revision or 0))
            elif step == "slot_edited":
                # Old edit facts deliberately keep their original revision.
                new_revision = int(revision) if p.get("terms_contract") == TERMS_CONTRACT else cur.revision
                slots[sid] = replace(cur, title=str(p.get("title") or cur.title),
                    duration_min=int(p.get("duration_min") or cur.duration_min), revision=new_revision)
                # A terms-only edit invalidates pending delivery approvals, not
                # milestones already accepted by the provider at unchanged time.
                # A combined time move receives a fresh reminder plan instead.
                together = payloads[index].get("changes") or ()
                if reminders is not None and new_revision != cur.revision and not any(
                        c.get("slot_id") == sid and c.get("step") == "slot_rescheduled" for c in together):
                    reminders.update((sid, minutes, new_revision) for key, minutes, rev in list(reminders)
                                     if key == sid and rev == cur.revision)
            elif step == "slot_closed":
                slots[sid] = replace(cur, status="closed")
        if changes is not None and cur is not None and (updated := slots.get(sid)) is not None and updated != cur:
            # Consumer history sees only transitions this canonical reducer actually accepted.
            changes.append((index, step, cur, updated))
    return slots


def upcoming(slots: dict[str, Slot], *, now_ms: int, status: str | None = None, customer_id: str | None = None) -> list[Slot]:
    rows = (s for s in slots.values() if s.starts_at_ms > now_ms and (status is None or s.status == status)
            and (customer_id is None or s.customer_id == customer_id))
    return sorted(rows, key=lambda s: (s.starts_at_ms, s.slot_id))


def selection_ref(slot: Slot, *, tenant_id: str, business_id: str, customer_id: str, operation: str) -> str:
    """Bind a displayed slot to the exact current participant, scope and terms."""
    return hashlib.sha256(json.dumps(
        [tenant_id, business_id, customer_id, operation, slot.slot_id, slot.revision,
         slot.status, slot.customer_id, slot.starts_at_ms, slot.duration_min, slot.title],
        ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()[:20]


def _parse_start(parts: list[str], tz: str) -> int:
    try:
        return int(datetime.strptime(" ".join(parts[:2]), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(tz)).timestamp() * 1000)
    except ValueError as exc:
        raise ValueError("slot_datetime_invalid") from exc


def parse_slot(arg: str, *, now_ms: int, tz: str = "Europe/Moscow") -> dict[str, Any]:
    """``YYYY-MM-DD HH:MM [minutes] title`` in the business timezone."""
    parts = str(arg or "").split()
    if len(parts) < 3:
        raise ValueError("slot_format: /add_slot 2026-10-30 15:00 60 Название")
    starts_at_ms = _parse_start(parts, tz)
    duration, rest = (int(parts[2]), parts[3:]) if parts[2].isdigit() else (60, parts[2:])
    title = " ".join(rest).strip()[:120]
    if not title or not 5 <= duration <= MAX_DURATION_MIN:
        raise ValueError("slot_title_or_duration_invalid")
    if starts_at_ms <= now_ms:
        raise ValueError("slot_in_past")
    return dict(step="slot_opened", slot_id=projection.stable_id("slot", starts_at_ms, title), title=title,
                starts_at_ms=starts_at_ms, duration_min=duration)


def bind_catalog_slot(change, title, offering_id, facts):
    """Preserve first-write historical slot IDs; new catalog slots use exact offering identity."""
    opened = {p["slot_id"]: p for p in reversed(facts) if p.get("step") == "slot_opened" and p.get("slot_id")}
    ids = [sid for sid, p in opened.items() if p.get("offering_id") == offering_id and p.get("starts_at_ms") == change["starts_at_ms"]]
    if len(ids) > 1:
        raise ValueError("несколько исторических записей услуги на это время")
    return {**change, "title": title, "offering_id": offering_id, "slot_id": ids[0] if ids else stable_id("slot", change["starts_at_ms"], "offering", offering_id)}

def parse_sessions(arg: str, *, now_ms: int, tz: str = "Europe/Moscow") -> list[dict[str, Any]]:
    """``YYYY-MM-DD HH:MM minutes N title``: N daily sessions of one event (donor EventSession model)."""
    parts = str(arg or "").split()
    if len(parts) < 5 or not parts[2].isdigit() or not parts[3].isdigit():
        raise ValueError("sessions_format: /add_sessions 2026-10-30 19:00 60 3 Марафон")
    count = int(parts[3])
    if not 2 <= count <= MAX_SESSIONS:
        raise ValueError("sessions_count_invalid")
    first = parse_slot(" ".join(parts[:3] + parts[4:]), now_ms=now_ms, tz=tz)
    series = projection.stable_id("series", first["starts_at_ms"], first["title"], count)
    return [dict(first, slot_id=projection.stable_id("slot", at, first["title"], series), starts_at_ms=at,
                 series_id=series, position=i+1, session_count=count) for i, at in enumerate(range(first["starts_at_ms"], first["starts_at_ms"] + count * 86_400_000, 86_400_000))]


def edit(slot: Slot | None, arg: str, *, slots: dict[str, Slot] | None = None) -> dict[str, Any]:
    """Owner edits title and/or duration: ``[minutes] [new title]``."""
    if slot is None or slot.status == "closed":
        raise ValueError("slot_not_found")
    parts = str(arg or "").split()
    duration = int(parts.pop(0)) if parts and parts[0].isdigit() else 0
    title = " ".join(parts).strip()[:120]
    if not title and not duration:
        raise ValueError("edit_format: /edit_slot N [минуты] [название]")
    if duration and not 5 <= duration <= MAX_DURATION_MIN:
        raise ValueError("slot_title_or_duration_invalid")
    if (title or slot.title, duration or slot.duration_min) == (slot.title, slot.duration_min):
        raise ValueError("slot_terms_unchanged")
    change = edit_fact(slot, title=title, duration=duration)
    if slots is not None:
        validate_schedule_changes(slots, [change])
    return change

def edit_fact(slot: Slot, *, title: str, duration: int) -> dict[str, Any]:
    return {"step": "slot_edited", "slot_id": slot.slot_id, "title": title, "duration_min": duration,
            "interval_contract": INTERVAL_CONTRACT, "expected_revision": slot.revision,
            "expected_duration_min": slot.duration_min, "expected_title": slot.title,
            "expected_starts_at_ms": slot.starts_at_ms, "terms_contract": TERMS_CONTRACT,
            "revision": slot.revision + (slot.status == "booked")}


def reschedule(slot: Slot | None, arg: str, *, now_ms: int, tz: str = "Europe/Moscow", slots: dict[str, Slot] | None = None) -> dict[str, Any]:
    """Owner moves a session (donor ``reschedule_event_notifications``): new revision voids unsent reminders."""
    if slot is None or slot.status == "closed":
        raise ValueError("slot_not_found")
    parts = str(arg or "").split()
    if len(parts) != 2:
        raise ValueError("reschedule_format: /reschedule_slot N 2026-10-30 15:00")
    at = _parse_start(parts, tz)
    if at <= now_ms:
        raise ValueError("slot_in_past")
    if at == slot.starts_at_ms:
        raise ValueError("slot_time_unchanged")
    change = reschedule_fact(slot, at, now_ms=now_ms)
    if slots is not None:
        validate_schedule_changes(slots, [change])
    return change


def reschedule_fact(slot, at, *, now_ms):
    return dict(step="slot_rescheduled", slot_id=slot.slot_id, starts_at_ms=at,
                previous_starts_at_ms=slot.starts_at_ms, revision=slot.revision+1, interval_contract=INTERVAL_CONTRACT,
                reminders_at_ms=[ms for ms, _ in reminder_plan(replace(slot, starts_at_ms=at), now_ms=now_ms)])


_NATIVE_BOOKING_ID = re.compile(r"(vk|max):([1-9][0-9]*):([1-9][0-9]*)")


def booking_customer_key(user_id: str, channel: str, account: str = "", *, crm_customer: str = "") -> str:
    """Provider-scoped identity, retaining historical Telegram ownership."""
    key = ("private:"+json.dumps([channel,account,user_id,crm_customer],separators=(",",":")) if channel in PRIVATE_CUSTOMER_REPLY_RECIPIENTS else user_id if channel in ("", "telegram") else f"{channel}:{account}:{user_id}")
    if channel in ("", "telegram") and key.startswith(("vk:", "max:", "cp:", "private:")) or channel not in ("", "telegram") and not booking_native_route(key):
        raise ValueError("booking_identity_unverified")
    return key


def booking_native_route(customer_id: str) -> tuple[str, str, str] | None:
    if match := _NATIVE_BOOKING_ID.fullmatch(customer_id): return match.groups()
    return private[:3] if (private := _private_booking_identity(customer_id)) else None


def _private_booking_identity(key):
    if not key.startswith("private:"): return None
    try: parts=json.loads(key[8:])
    except (ValueError,TypeError): return None
    if not isinstance(parts,list) or len(parts)!=4 or not all(isinstance(v,str) and 0<len(v)<=512 and v==v.strip() for v in parts) or parts[0] not in PRIVATE_CUSTOMER_REPLY_RECIPIENTS or not private_event_recipient(parts[0],parts[2],parts[1]) or key!="private:"+json.dumps(parts,separators=(",",":")):
        return None
    return tuple(parts)


def private_booking_active(store,tenant,business,key):
    from application.organization.projector import active_businesses
    from crm.customer_registry import CustomerRegistry
    route=_private_booking_identity(key)
    return bool(route and business in dict(active_businesses(store,tenant_id=tenant)) and CustomerRegistry.active_identity_owner(store,tenant_id=tenant,business_id=business,channel=route[0],provider_account_id=route[1],external_subject=route[2])==route[3])



def resolve_private_booking_customer(store, tenant_id, business, user_id, channel, account, execution_business):
    """Resolve the current CRM-bound private booking identity before any route mutation."""
    from crm.customer_registry import CustomerRegistry

    crm = CustomerRegistry.active_identity_owner(store, tenant_id=tenant_id, business_id=business, channel=channel, external_subject=user_id, provider_account_id=account) if account and business else None
    customer_id = booking_customer_key(user_id, channel, account or "", crm_customer=crm or "")
    if not private_booking_active(store, tenant_id, business, customer_id) or execution_business() not in ("", None, business):
        raise ValueError("booking_private_identity_unverified")
    return customer_id


def book(slots: dict[str, Slot], slot: Slot | None, *, customer_id: str, now_ms: int) -> dict[str, Any]:
    if slot is None or slot.status != "open" or slot.starts_at_ms <= now_ms:
        raise ValueError("slot_unavailable")
    if _customer_interval_conflict(slots, replace(slot, customer_id=customer_id)):
        raise ValueError("booking_time_conflict")
    return dict(step="booked", slot_id=slot.slot_id, customer_id=customer_id, revision=slot.revision+1,
                interval_contract=INTERVAL_CONTRACT, reminders_at_ms=[ms for ms, _ in reminder_plan(slot, now_ms=now_ms)])


def _owned_booking(slot: Slot | None, customer_id: str, now_ms: int) -> Slot:
    if slot is None or slot.status != "booked" or slot.customer_id != customer_id:
        raise ValueError("booking_not_found")
    if slot.starts_at_ms <= now_ms:
        raise ValueError("booking_already_started")
    return slot


def cancel(slot: Slot | None, *, customer_id: str, now_ms: int) -> dict[str, Any]:
    owned = _owned_booking(slot, customer_id, now_ms)
    return {"step": "booking_cancelled", "slot_id": owned.slot_id, "customer_id": customer_id, "revision": owned.revision}


def customer_booking(slots: dict[str, Slot], slot_id: str, *, customer_id: str, now_ms: int, is_member: bool = False) -> Slot:
    """Return only the participant's upcoming booked slot (never staff)."""
    if is_member:
        raise ValueError("customer_role_required")
    return _owned_booking(slots.get(slot_id), customer_id, now_ms)


def customer_businesses(slots_by_business: dict[str, dict[str, Slot]], *, customer_id: str, member_business_ids: set[str]) -> list[str]:
    """Donor bookings.list_customer_businesses: businesses with this customer's bookings, minus staff ones."""
    return sorted(b for b, slots in slots_by_business.items() if b not in member_business_ids
                  and any(s.customer_id == customer_id for s in slots.values()))


def reminder_plan(slot: Slot, *, now_ms: int) -> list[tuple[int, str]]:
    plan = [(slot.starts_at_ms - m * 60_000, label) for m, label in REMINDER_OFFSETS_MIN]
    return [(ms, label) for ms, label in plan if ms > now_ms]


def due_reminders(slots: dict[str, Slot], *, now_ms: int, sent: set[tuple[str, int, int]]) -> list[tuple[Slot, int, str]]:
    """Due, undelivered reminders. Idempotency key (slot, offset, revision); only the closest offset is sent
    when several came due at once (late booking), the skipped earlier ones are implied."""
    out = []
    for slot in slots.values():
        if slot.status != "booked" or slot.starts_at_ms <= now_ms or slot.customer_id.startswith("cp:"):
            continue
        ready = [(minutes, label) for minutes, label in REMINDER_OFFSETS_MIN if slot.starts_at_ms - minutes * 60_000 <= now_ms]
        if ready and (slot.slot_id, min(ready)[0], slot.revision) not in sent:
            out.append((slot, *min(ready)))
    return out


def sent_reminders(payloads: list[dict[str, Any]]) -> set[tuple[str, int, int]]:
    sent: set[tuple[str, int, int]] = set()
    replay(payloads, reminders=sent)
    return sent


def booking_message_identity(tenant_id, business_id, provider, account, context):
    """Same durable identity for approval deduplication and receipt recovery."""
    return hashlib.sha256(json.dumps([tenant_id, business_id, provider, account or "", context], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def native_reminder_job(slot, minutes, tenant_id, business_id):
    route = booking_native_route(slot.customer_id)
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


def inactive_imported_booking_routes(facts, store, tenant, business, now_ms=0, *, slot_ids=None):
    """Keep the occupied appointment, but recheck its imported CRM recipient before disclosure."""
    from crm.customer_registry import CustomerRegistry

    slots = replay(facts, changes=(transitions := []))
    links = {new.slot_id: facts[i] for i, step, _, new in transitions if step in {"booking_customer_linked", "booked"}}
    selected = set(slots) if slot_ids is None else slot_ids
    return {sid for sid,slot in slots.items() if sid in selected and slot.customer_id.startswith("private:") and not private_booking_active(store,tenant,business,slot.customer_id)} | {sid for sid, p in links.items() if sid in selected and p["step"] == "booking_customer_linked" and slots[sid].status != "closed" and slots[sid].starts_at_ms > now_ms
            and (not business or p.get("business_id") != business or not CustomerRegistry.owns_active_identity(store, tenant_id=tenant, business_id=business,
                customer_id=p["crm_customer_id"], channel=(route := booking_native_route(p["customer_id"]) or ("telegram", "", p["customer_id"]))[0],
                external_subject=route[2]))}


def linked_delivery_routes(facts, slot, *, scoped):
    """Existing verification links are the only alternate reminder coordinates."""
    from application.business_flows import event_channels

    for (sid, owner, channel), subject in sorted(event_channels.channels(facts).items()):
        if (sid, owner) != (slot.slot_id, slot.customer_id) or channel not in {"vk", "max"} or subject == owner or owner.startswith("cp:") or (booking_native_route(owner) and not scoped):
            continue
        if (route := booking_native_route(subject)) and route[0] == channel and scoped:
            yield route
        elif not route and subject.count(":") < 2:
            yield channel, "", subject.removeprefix(channel + ":")



def validate_approved_reminder(store, tenant_id, business_id, provider, payload, context, *, notice=False):
    """Recheck the current booking and verified recipient immediately before external delivery."""
    kind = "booking_notice" if notice else "booking_reminder"
    try:
        facts = projection.bookings_facts(projection.flow_payloads(store, tenant_id=tenant_id, event_type="bookings@v1"), business_id=business_id)
        slot = replay(facts)[context["slot_id"]]
        channel=provider.removesuffix("_messaging")
        coordinate={**PRIVATE_CUSTOMER_REPLY_RECIPIENTS,"vk":"peer_id","max":"user_id"}[channel]
        recipient, revision, owner = context["recipient"], context["revision"], context["customer_id"]
        route = (channel, str(payload.get("provider_account_id") or ""), recipient)
        now = int(time.time()*1000)
        if slot.slot_id in inactive_imported_booking_routes(facts, store, tenant_id, business_id, now) or slot.revision != revision or payload.get(coordinate) != private_event_recipient(channel,recipient,route[1]) or payload.get("chat_id") or not business_id or (route[1] and not projection.bookings_business_scope_required()):
            raise ValueError("stale booking message")
        linked = route in linked_delivery_routes(facts, slot, scoped=projection.bookings_business_scope_required())
        primary = booking_native_route(owner) == route
        if channel in PRIVATE_CUSTOMER_REPLY_RECIPIENTS and (not primary or not private_booking_active(store,tenant_id,business_id,owner)): raise ValueError("booking_private_identity_changed")
        if notice:
            states = {"booked": ("booked", owner), "booking_cancelled": ("open", ""), "slot_rescheduled": ("booked", owner), "slot_edited": ("booked", owner)}
            if now < slot.starts_at_ms and states[context["step"]] == (slot.status, slot.customer_id) and (primary or route[1] and linked and context["step"] in {"slot_rescheduled", "slot_edited"}):
                return
        elif slot.status == "booked" and slot.customer_id == owner:
            minutes = context["minutes"]
            if minutes in REMINDER_KIND and slot.starts_at_ms-minutes*60_000 <= now < slot.starts_at_ms and (primary or linked):
                return
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        pass
    raise RuntimeError(kind+"_no_longer_eligible")


def zone_label(tz: str) -> str:
    """Short zone label for owner texts (МСК for Europe/Moscow, otherwise the IANA name)."""
    return "МСК" if tz == "Europe/Moscow" else str(tz)


def fmt(slot: Slot, tz: str = "Europe/Moscow") -> str:
    when = datetime.fromtimestamp(slot.starts_at_ms / 1000, ZoneInfo(tz)).strftime("%d.%m %H:%M")
    day = f" · день {slot.position}/{slot.session_count}" if slot.session_count > 1 else ""
    return f"{when} {zone_label(tz)} · {slot.title} ({slot.duration_min} мин){day}"


__all__ = [
    "REMINDER_OFFSETS_MIN", "Slot", "book", "cancel", "due_reminders", "edit", "fmt", "parse_sessions",
    "parse_slot", "reminder_plan", "replay", "reschedule", "sent_reminders", "upcoming",
]


def private_booking_plain_reply(body, text, markup):
    if body.get("_booking_plain") and markup:
        return text + "\n\nОтправьте код действия отдельным сообщением:\n" + "\n".join(f'{button["text"][:40]}: {button["callback_data"]}' for row in markup.get("inline_keyboard", []) for button in row), None
    return text, markup
