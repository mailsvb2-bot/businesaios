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

    @property
    def next_action(self) -> str:  # donor _next_action
        if self.cohort == "repeat":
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


def lead_id_for(c: Candidate) -> str:
    return stable_id("lead", f"reactivation:{c.customer_id}:{c.last_ms}")


def candidate_code(c: Candidate, *, tenant_id: str, business_id: str) -> str:
    return stable_id("ret", (tenant_id, business_id, lead_id_for(c)))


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
        rows.append(
            f"• {c.customer_id} — прошлых записей: {c.past_bookings}, прошло {c.inactive_days} дн.{mark} · /reactivate {code}"
        )
    return (
        f"🔁 Клиенты для возврата (после окончания последней записи ≥ {inactive_days} дн., без текущих и будущих записей)\n"
        + ("\n".join(rows) or "Таких клиентов нет.")
        + "\n\nПосещение по записи не подтверждено. Выберите код из строки клиента. Создаётся лид, сообщение не отправляется."
    )
