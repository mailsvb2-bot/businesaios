"""Project booking cohorts and create reactivation leads; outreach stays behind sales approval."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from application.business_flows.projection import stable_id
from application.business_flows.sales import Stage, State

DAY_MS = 86_400_000


@dataclass(frozen=True)
class Candidate:
    customer_id: str
    cohort: str
    past_bookings: int
    last_ms: int
    inactive_days: int
    paid_orders: int = 0

    @property
    def next_action(self) -> str:  # donor _next_action
        if self.cohort == "one_time_customer" or (self.cohort == "repeat" and not self.paid_orders):
            return "Подготовить повторное предложение для клиента"
        return "Подготовить предложение для возврата клиента"


def candidates(slots: dict[str, Any], *, now_ms: int, inactive_days: int = 45) -> list[Candidate]:
    seen: dict[str, list[tuple[int, int]]] = {}
    active: set[str] = set()
    for s in slots.values():
        if not s.customer_id or s.status != "booked":
            continue
        ends_at_ms = s.starts_at_ms + s.duration_min * 60_000
        if ends_at_ms > now_ms:
            active.add(s.customer_id)
        else:
            seen.setdefault(s.customer_id, []).append((s.starts_at_ms, ends_at_ms))
    out = []
    for cid, times in seen.items():
        idle = (now_ms - max(end for _, end in times)) // DAY_MS
        if cid in active or idle < inactive_days:
            continue
        last_start = max(start for start, _ in times)
        out.append(Candidate(cid, "repeat" if len(times) > 1 else "winback", len(times), last_start, idle))
    return sorted(out, key=lambda c: (-c.past_bookings, -c.inactive_days, c.customer_id))


def commercial_candidates(slots, admin_rows, sales_rows, *, now_ms: int, inactive_days: int) -> list[Candidate]:
    """U-010 paid customer cohorts plus explicitly separate booking-only review.

    Use accepted manual payment evidence, not sales stage or booking alone.
    Preserve the booking-only workflow; don't turn it into paid evidence.
    """
    from application.business_flows import admin

    admin_rows = [(at, p) for at, p in admin_rows if 0 < at <= now_ms]
    ledger = admin.replay([p for _, p in admin_rows])
    paid_at: dict[str, int] = {}
    paid_by_customer: dict[str, list[int]] = {}
    last_activity: dict[str, int] = {}
    seen_refunds = set()
    for at, p in admin_rows:
        if p.get("step") == "payment_recorded":
            paid_at.setdefault(p["payment_id"], at)
        elif p.get("step") == "payment_refunded":
            payment = ledger.payments.get(p.get("payment_id"))
            key = (p.get("payment_id"), p.get("refund_id"))
            if payment and key not in seen_refunds and p.get("refund_id") in payment.refunds:
                seen_refunds.add(key)
                cid = payment.customer_id
                last_activity[cid] = max(last_activity.get(cid, 0), at)
    for pid, payment in ledger.payments.items():
        cid, at = payment.customer_id, paid_at.get(pid, 0)
        if cid and at:
            last_activity[cid] = max(last_activity.get(cid, 0), at)
            paid_by_customer.setdefault(cid, [])
            if payment.remaining_minor > 0:
                paid_by_customer[cid].append(at)
    seen_inbound = set()
    for at, p in sales_rows:
        cid = str(p.get("customer_id") or "")
        key = (cid, p.get("source"), p.get("provider_account_id"), p.get("dedupe_key"))
        if p.get("step") == "lead_inbound" and cid and p.get("dedupe_key") and key not in seen_inbound and 0 < at <= now_ms:
            seen_inbound.add(key)
            last_activity[cid] = max(last_activity.get(cid, 0), at)
    active: set[str] = set()
    booking_counts: dict[str, int] = {}
    for slot in slots.values():
        if slot.status != "booked" or not slot.customer_id:
            continue
        cid, end = slot.customer_id, slot.starts_at_ms + slot.duration_min * 60_000
        if end > now_ms:
            active.add(cid)
        else:
            booking_counts[cid] = booking_counts.get(cid, 0) + 1
            last_activity[cid] = max(last_activity.get(cid, 0), end)
    excluded = active | ledger.archived_customers
    result = []
    for cid, times in paid_by_customer.items():
        idle = (now_ms - last_activity[cid]) // DAY_MS
        cohort = "inactive_customer" if idle >= 90 else "one_time_customer" if len(times) == 1 and idle >= 30 else ""
        if cid not in excluded and times and cohort:
            result.append(Candidate(cid, cohort, booking_counts.get(cid, 0), last_activity[cid], idle, len(times)))
    return sorted(result, key=lambda c: (-c.inactive_days, c.customer_id)) + [
        c for c in candidates(slots, now_ms=now_ms, inactive_days=inactive_days)
        if c.customer_id not in paid_by_customer and c.customer_id not in excluded
        and now_ms - last_activity.get(c.customer_id, 0) >= inactive_days * DAY_MS
    ]


def confirmed_return_customers(
    sales_rows: list[tuple[int, dict]], booking_rows: list[tuple[int, dict]],
    series_rows: list[tuple[int, dict]], *, now_ms: int,
) -> set[str]:
    """A return is a new accepted booking *after* a reactivation lead,
    with later attendance for the same current customer and slot. Creating
    a lead, past bookings, duplicate facts, cancelled slots and no-shows
    are not returns. This is chronological evidence, not proof of causal
    attribution to a message or payment.
    """
    from application.business_flows import bookings, event_series

    lead_at: dict[str, int] = {}
    for at, fact in sales_rows:
        customer = str(fact.get("customer_id") or "")
        if (0 < at <= now_ms and customer and fact.get("lead_id") and fact.get("step") == "lead_added"
                and fact.get("source") in {"reactivation:repeat", "reactivation:winback", "reactivation:one_time_customer", "reactivation:inactive_customer"}):
            lead_at[customer] = min(at, lead_at.get(customer, at))
    if not lead_at:
        return set()

    changes: list[tuple[int, str, bookings.Slot, bookings.Slot]] = []
    slots = bookings.replay([fact for _, fact in booking_rows], changes=changes)
    claims: dict[str, tuple[str, int]] = {}
    for index, step, before, after in changes:
        if step == "booked" and before.status == "open" and after.status == "booked":
            # Use only state transitions accepted by the canonical booking reducer.
            claims[after.slot_id] = (after.customer_id, booking_rows[index][0])
        elif step in {"booking_cancelled", "slot_closed", "booking_customer_linked"}:
            claims.pop(after.slot_id, None)

    observed: dict[tuple[str, str], tuple[str, int]] = {}
    for at, fact in series_rows:
        if not 0 < at <= now_ms:
            continue
        for row in event_series.expand([fact]):
            if row.get("step") == "attendance" and row.get("slot_id") and row.get("customer_id"):
                key = (str(row["slot_id"]), str(row["customer_id"]))
                status = str(row.get("status") or "")
                prior = observed.get(key)
                if prior is None or at >= prior[1]:
                    # Contradictory same-time attestations cannot prove a return.
                    observed[key] = (status if prior is None or at > prior[1] or prior[0] == status else "unknown", at)

    returned = set()
    for sid, (customer, claim_at) in claims.items():
        slot = slots.get(sid)
        status, attended_at = observed.get((sid, customer), ("", 0))
        if (customer in lead_at and lead_at[customer] < claim_at <= now_ms
                and slot and slot.status == "booked" and slot.customer_id == customer
                and slot.starts_at_ms <= attended_at <= now_ms and claim_at < attended_at
                and status == "attended"):
            returned.add(customer)
    return returned


def lead_id_for(c: Candidate) -> str:
    return stable_id("lead", f"reactivation:{c.customer_id}:{c.last_ms}")


def candidate_code(c: Candidate, *, tenant_id: str, business_id: str) -> str:
    review = (c.cohort, c.paid_orders) if c.paid_orders else ()
    return stable_id("ret", (tenant_id, business_id, lead_id_for(c), *review))


def prepare(sales: State, cands: list[Candidate], ref: str, *, tenant_id: str, business_id: str) -> tuple[dict[str, Any] | None, Candidate]:
    """Resolve the current cycle without replacing an already persisted lead ID."""
    ref = str(ref or "").strip()
    c = next((row for row in cands if candidate_code(row, tenant_id=tenant_id, business_id=business_id) == ref), None)
    if c is None:
        raise ValueError("кандидат не найден или больше не подходит — возьмите код из /retention")
    lid = lead_id_for(c)
    existing = sales.leads.get(lid)
    if existing is not None:
        if existing.stage == Stage.WON:
            raise ValueError("этот цикл возврата уже завершён оплатой")
        return None, c
    fact = {
        "step": "lead_added",
        "lead_id": lid,
        "name": f"Возврат: {c.customer_id}"[:80],
        "source": f"reactivation:{c.cohort}",
        "customer_id": c.customer_id,
    }
    return fact, c


def text(cands: list[Candidate], sales: State, *, inactive_days: int, tenant_id: str, business_id: str) -> str:
    rows = []
    for c in cands:
        mark = " · лид создан" if lead_id_for(c) in sales.leads else ""
        code = candidate_code(c, tenant_id=tenant_id, business_id=business_id)
        basis = f"оплат с ненулевым остатком: {c.paid_orders} · {c.next_action} · " if c.paid_orders else ""
        rows.append(
            f"• {c.customer_id} — {basis}прошлых записей: {c.past_bookings}, прошло {c.inactive_days} дн.{mark} · /reactivate {code}"
        )
    return (
        f"🔁 Клиенты для возврата (первая оплата: 30 дн., неактивные платившие: 90 дн.; только запись: {inactive_days} дн.)\n"
        + ("\n".join(rows) or "Таких клиентов нет.")
        + "\n\nПосещение по записи не подтверждено. Выберите код из строки клиента. Создаётся лид, сообщение не отправляется."
    )
