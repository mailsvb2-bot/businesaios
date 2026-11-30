from __future__ import annotations

from typing import Any


_SCOPE_TITLES = {"monthly": "Ежемесячно", "month": "Ежемесячно", "yearly": "Ежегодно", "year": "Ежегодно",
                 "once": "Разово", "one_time": "Разово"}


def scope_hint(scope: str) -> str:
    """Billing period of a ClientPlatform plan; audio-course rhythms are not a tariff scope here."""
    s = (scope or "").strip().lower()
    if s in {"morning", "evening", "both"}:
        return ""
    return _SCOPE_TITLES.get(s, "")


def build_plan_confirmation_text(plan: dict[str, Any]) -> str:
    title = str(plan.get("title") or "Тариф").strip()
    scope = scope_hint(str(plan.get("scope") or plan.get("plan_code") or ""))
    days = int(plan.get("days") or 0) if str(plan.get("days") or "").strip() else 0
    price = int(plan.get("price") or 0)
    desc = str(plan.get("description") or "").strip()
    schedule = str(plan.get("schedule") or "").strip()
    terms = str(plan.get("terms_short") or "").strip()

    lines = [f"✅ Вы выбрали тариф: {title}", ""]
    parts = []
    if scope:
        parts.append(scope)
    if days:
        parts.append(f"{days} дней")
    if parts:
        lines.append(" • ".join(parts))
    if price > 0:
        lines.append(f"Цена: {price} ₽")
    lines.append("")
    if desc:
        lines.append(desc)
        lines.append("")
    if days:
        lines.append(f"Длительность: {days} дней")
        lines.append("")
    if schedule:
        lines.append("Расписание:")
        lines.append(schedule)
        lines.append("")
    lines.append("Условия:")
    lines.append(terms if terms else "Оплата разовая. Доступ выдаётся автоматически после успешной оплаты.")
    lines.append("")
    lines.append("Нажмите «Оплатить выбранный тариф», чтобы перейти к оплате.")
    return "\n".join(lines)
