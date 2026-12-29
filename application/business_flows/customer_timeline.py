"""Customer chronology for the owner (partial port of ClientPlatform customer_timeline).

Pure read model of current bookings and accepted historical booking transitions.
No synthetic effects, no alternate booking owner.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

CANON_CUSTOMER_TIMELINE = True
MSK = timezone(timedelta(hours=3))
_ATT = {"attended": "пришёл", "no_show": "не пришёл"}


@dataclass(frozen=True)
class Entry:
    at_ms: int
    kind: str
    title: str
    detail: str = ""

    def __post_init__(self) -> None:  # donor CustomerTimelineEntry invariants
        if not self.kind or not self.title or self.at_ms < 0:
            raise ValueError("timeline entry needs kind, title and a non-negative time")


def build(customer_id: str, slots: list[Any], series: Any, *, now_ms: int) -> list[Entry]:
    att = getattr(series, "attendance", {}) or {}
    out: list[Entry] = []
    for x in slots:
        if x.customer_id != customer_id:
            continue
        title = getattr(x, "title", "") or "Встреча"
        out.append(Entry(x.starts_at_ms, "booking", "Запись", title[:120]))
        mark = att.get((x.slot_id, customer_id))
        if mark in _ATT:
            out.append(Entry(x.starts_at_ms + 1, f"attendance:{mark}", "Посещение", _ATT[mark]))
        elif x.starts_at_ms <= now_ms and x.status == "booked":
            out.append(Entry(x.starts_at_ms + 1, "attendance:unknown", "Посещение", "не отмечено"))
    return sorted(out, key=lambda e: (e.at_ms, e.kind))


def lead_customer_key(lead: Any) -> str:
    """Use the exact existing native booking coordinate when complete; otherwise isolate the lead view, never merge raw IDs."""
    from application.business_flows import bookings, sales

    subject, channel, account = lead.customer_id, lead.source.casefold(), lead.provider_account_id
    if not subject:
        return ""
    if channel == "telegram" and ":" not in subject:
        return subject
    if channel in {"vk", "max"} and sales.native_followup_route("scoped", channel, subject, account, lead.conversation_ref):
        return bookings.booking_customer_key(subject, channel, account)
    return "lead-view:" + hashlib.sha256((channel + "\0" + lead.lead_id).encode()).hexdigest()


def customer_ref(customer_id: str) -> str:
    """Keep old safe callbacks; opaque native/long IDs must not become delimiters."""
    if len(customer_id) <= 40 and ":" not in customer_id and not customer_id.startswith("~"):
        return customer_id
    return opaque_customer_ref(customer_id)


def opaque_customer_ref(customer_id: str) -> str:
    return "~" + hashlib.sha256(customer_id.encode()).hexdigest()[:24]


def resolve_customer_ref(ref: str, known_ids: list[str]) -> str:
    if not ref.startswith("~"):
        return ref
    matches = {cid for cid in known_ids if opaque_customer_ref(cid) == ref}
    if len(matches) != 1:
        raise ValueError("unknown customer")
    return matches.pop()


def lifecycle_entries(rows: list[tuple[int, dict[str, Any]]]) -> dict[str, list[Entry]]:
    """Keep the former participant after cancellation/closure or rebooking.

    Use actual accepted changes from the existing booking reducer, not raw
    events which may have lost a revision race or belong to another participant.
    The event-store timestamp records the change; the appointment date remains
    in the detail and is not mistaken for the time the change was made.
    """
    from application.business_flows import bookings

    changes: list[tuple[int, str, bookings.Slot, bookings.Slot]] = []
    bookings.replay([p for _, p in rows], changes=changes)
    result: dict[str, list[Entry]] = {}
    labels = {"booking_cancelled": "Запись отменена", "slot_closed": "Запись закрыта",
              "slot_rescheduled": "Запись перенесена", "slot_edited": "Условия записи изменены"}
    for index, step, before, after in changes:
        if before.status != "booked" or not before.customer_id or step not in labels:
            continue
        at = rows[index][0]
        if not isinstance(at, int) or at < 0:
            continue
        def when(slot: bookings.Slot) -> str:
            return datetime.fromtimestamp(slot.starts_at_ms / 1000, MSK).strftime("%d.%m.%Y %H:%M МСК")
        detail = f"{before.title[:120]} · {when(before)}"
        if step == "slot_rescheduled":
            detail += f" → {when(after)}"
        elif step == "slot_edited":
            detail += f" → {after.title[:120]}, {after.duration_min} мин."
        result.setdefault(before.customer_id, []).append(Entry(at, f"booking:{step}", labels[step], detail))
    return result


def format_lines(entries: list[Entry], *, max_entries: int = 8) -> tuple[str, ...]:
    """Donor format_customer_timeline_lines: newest tail, hidden-count notice, dd.mm.yyyy dates (МСК)."""
    if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
        raise ValueError("max_entries must be a positive integer")
    selected = entries[-max_entries:]
    lines = [f"• Показаны последние {len(selected)} из {len(entries)} событий"] if len(entries) > len(selected) else []
    for e in selected:
        day = datetime.fromtimestamp(e.at_ms / 1000, MSK).strftime("%d.%m.%Y")
        lines.append(f"• {day} · {e.title}" + (f" — {e.detail}" if e.detail else ""))
    return tuple(lines)


_HISTORY_PAGE_SIZE = 8
_HISTORY_CURSOR = re.compile(r"(0|[1-9][0-9]{0,4})-([0-9a-f]{12})")


def history_page(
    entries: list[Entry], *, business_id: str, customer_id: str, cursor: str | None = None
) -> tuple[tuple[str, ...], tuple[str, str] | None, tuple[str, str] | None]:
    """Page the existing chronological projection without storing or trusting callback snapshots.

    A changing source invalidates an old continuation instead of skipping or duplicating events.
    Callback digest is a stale-read fence, not an authorization or identity credential.
    """
    if not entries:
        raise ValueError("unknown timeline")
    snapshot = json.dumps(
        [business_id, customer_id, [[e.at_ms, e.kind, e.title, e.detail] for e in entries]],
        ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )
    fingerprint = hashlib.sha256(snapshot.encode()).hexdigest()[:12]
    page = 0
    if cursor is not None:
        match = _HISTORY_CURSOR.fullmatch(cursor)
        if not match or match[2] != fingerprint:
            raise ValueError("changed timeline")
        page = int(match[1])
    pages = (len(entries) + _HISTORY_PAGE_SIZE - 1) // _HISTORY_PAGE_SIZE
    if page >= pages:
        raise ValueError("invalid timeline page")
    end = len(entries) - page * _HISTORY_PAGE_SIZE
    begin = max(0, end - _HISTORY_PAGE_SIZE)
    lines = format_lines(entries) if page == 0 else format_lines(entries[begin:end])
    ref = opaque_customer_ref(customer_id)
    newer = ("◀️ Новее", f"cpm:cust-time:{ref}:{page - 1}-{fingerprint}") if page else None
    older = ("Ранее ➡️", f"cpm:cust-time:{ref}:{page + 1}-{fingerprint}") if page + 1 < pages else None
    return (*lines, f"Страница {page + 1}/{pages} · события {begin + 1}–{end} из {len(entries)}"), newer, older


__all__ = ["CANON_CUSTOMER_TIMELINE", "Entry", "build", "format_lines", "lifecycle_entries", "customer_ref", "resolve_customer_ref", "lead_customer_key", "history_page"]
