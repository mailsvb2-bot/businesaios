"""Owner-approved follow-ups via the original dialog, outside quiet hours and never after opt-out."""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Any

from advisory.funnel_intelligence import FollowupConstraintContext, assess_followup_constraints
from application.business_flows import sales as sl
from application.business_flows.projection import stable_id

CANON_SALES_FOLLOWUPS = True
HOURS = (1, 24, 72)
CLOSED = (sl.Stage.WON, sl.Stage.LOST)
MAX_ATTEMPTS = 3


def allowed(lead: sl.Lead) -> bool:
    return not lead.followup_route_block and not assess_followup_constraints(FollowupConstraintContext(
        paid=lead.stage == sl.Stage.WON, lead_closed=lead.stage in CLOSED,
        opted_out=lead.followup_suppressed,
        channel_available=bool(lead.customer_id) and (lead.source == "telegram" or (
            lead.source in {"vk", "max"} and bool(lead.conversation_ref and lead.provider_account_id))),
    )).blocked


def shift_out_of_night(due_ms: int, tz: str) -> int:
    now = datetime.fromtimestamp(due_ms / 1000, UTC)
    result = assess_followup_constraints(FollowupConstraintContext(), now=now,
                                         timezone_name=tz or "UTC", quiet_start=time(22), quiet_end=time(8))
    return int(result.defer_until.timestamp() * 1000) if result.defer_until else due_ms


def status(lead: sl.Lead) -> str:
    """Donor _sales_followup_message lines."""
    if lead.stage in CLOSED:
        return "Обращение закрыто."
    if lead.followup_suppressed:
        return "Клиент попросил больше не писать по этому каналу."
    if lead.followup_route_block in {"booking_conversion", "booking_evidence_unavailable"}:
        return ("Клиент уже записался. Повторное предложение остановлено." if lead.followup_route_block == "booking_conversion" else "Не удалось сверить записи клиента; отправка заблокирована.") + (" Предыдущая отправка ожидает сверки." if lead.followup_pending_id else "")
    if lead.followup_pending_id:
        return "Предыдущая отправка ожидает сверки; повтор запрещён."
    if lead.followup_route_block:
        return ("В другом обращении уже было запланировано сообщение. Отмените этот конфликтующий план и подтвердите новое решение вручную."
                if lead.followup_route_block == "conflict" else "В другом обращении этого клиента уже есть план или отправка на сверке. Повтор пока запрещён.")
    if lead.followup_id:
        day = datetime.fromtimestamp(lead.followup_due_ms / 1000, UTC).strftime("%d.%m %H:%M UTC")
        failed = (f"\nНе доставлено попыток: {lead.followup_attempts} из {MAX_ATTEMPTS}, повтор при следующей отправке."
                  if lead.followup_attempts else "")
        return f"Напоминание уже запланировано: {day}. Отменить: /lead_followup_cancel{failed}"
    if allowed(lead):
        return (
            "Сообщение уйдёт только по исходному каналу клиента после явной команды:\n"
            "/lead_followup N | 24 | Текст клиенту (1, 24 или 72 ч; ночью — перенос на 8:00).\n"
            "Если клиент попросил не писать: /lead_optout N | подтвердить"
        )
    return "Для этого обращения автоматическое напоминание сейчас недоступно."


def plan(st: sl.State, arg: str, *, now_ms: int, tz: str) -> dict[str, Any]:
    parts = [x.strip() for x in str(arg or "").split("|")]
    if len(parts) < 3 or not parts[2]:
        raise ValueError("формат: /lead_followup N | 24 | Текст клиенту")
    if not parts[1].isdigit() or int(parts[1]) not in HOURS:
        raise ValueError("через сколько часов: 1, 24 или 72")
    return plan_for_lead(sl.pick(st, parts[0]), parts[2], now_ms=now_ms, tz=tz, hours=int(parts[1]))


def plan_for_lead(lead, text, *, now_ms, tz, hours):
    if not allowed(lead):
        raise ValueError(status(lead) if lead.followup_route_block else "напоминание недоступно (нет исходного канала или клиент отказался)")
    if lead.followup_pending_id:
        raise ValueError("предыдущая отправка ожидает сверки; повтор запрещён")
    if lead.followup_id:
        raise ValueError("напоминание уже запланировано, сначала /lead_followup_cancel N")
    due = shift_out_of_night(now_ms + hours * 3_600_000, tz)
    return {
        "step": "followup_planned",
        "lead_id": lead.lead_id,
        "followup_id": stable_id("fup", lead.lead_id, now_ms),
        "due_ms": due,
        "text": text[:1000],
    }


def cancel(st: sl.State, ref: str) -> dict[str, Any]:
    lead = sl.pick(st, ref)
    if not lead.followup_id:
        raise ValueError("активного напоминания нет")
    return {"step": "followup_cancelled", "lead_id": lead.lead_id, "followup_id": lead.followup_id}


def optout(st: sl.State, arg: str) -> dict[str, Any]:
    ref, _, confirm = (x.strip() for x in str(arg or "").partition("|"))
    if confirm.casefold() != "подтвердить":
        raise ValueError("подтвердите: /lead_optout N | подтвердить")
    lead = sl.pick(st, ref)
    if lead.followup_suppressed:
        raise ValueError("уже запрещено")
    return {"step": "followup_optout", "lead_id": lead.lead_id}


def due(st: sl.State, *, now_ms: int) -> list[sl.Lead]:
    return [x for x in st.leads.values()
            if x.followup_id and not x.followup_pending_id and x.followup_due_ms <= now_ms and allowed(x)]


__all__ = ["CANON_SALES_FOLLOWUPS", "MAX_ATTEMPTS", "allowed", "cancel", "due", "optout", "plan", "shift_out_of_night", "status"]
