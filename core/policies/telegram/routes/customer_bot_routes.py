"""Customer side of a tenant's own Telegram bot -> DecisionCore actions.

Same route table and DecisionCore as the main bot, but a customer bot never
grants owner/admin commands: only ``owner_only=False`` routes pass, everything
else is refused with a pointer to the main bot. Business context (activity,
offerings, timezone) comes from the session the gateway built per route.
"""

from __future__ import annotations

from typing import Any

from core.policies.telegram.context import TelegramCtx, trusted_sales_business_scope
from core.policies.telegram.helpers import ProposedAction, propose, propose_message
from core.policies.telegram.routes.business_flow_routes import (
    BUSINESS_FLOW_COMMANDS,
    booking_callback,
    booking_deeplink,
)

# Literal mirror of application.business_flows.bot_gateway.SESSION_SOURCE (core must not import application).
CUSTOMER_SOURCE = "customer_bot_update"
CUSTOMER_COMMANDS: tuple[str, ...] = tuple(
    c for c, (_a, _o, owner_only) in BUSINESS_FLOW_COMMANDS.items() if not owner_only
)
_MENU_HINTS = {"/slots": "свободные слоты", "/book": "записаться", "/my_bookings": "мои записи",
               "/cancel_booking": "отменить запись", "/my_programs": "мои программы", "/my_orders": "мои заказы", "/me": "мой профиль",
               "/delete_my_data": "удалить мои данные"}  # fmt: skip


def is_customer_session(session: Any) -> bool:
    return isinstance(session, dict) and session.get("source") == CUSTOMER_SOURCE


def customer_menu_text(bot: dict[str, Any]) -> str:
    business = bot.get("business") if isinstance(bot.get("business"), dict) else {}
    name = str(bot.get("username") or "").strip()
    lines = [f"Здравствуйте! Это бот @{name}." if name else "Здравствуйте!"]
    activity = str(business.get("activity") or "").strip()
    if activity:
        lines.append(activity[:300])
    offerings = [str(o)[:80] for o in list(business.get("offerings") or [])[:5] if str(o).strip()]
    if offerings:
        lines.append("Что мы предлагаем: " + ", ".join(offerings))
    lines.append("")
    lines.extend(f"{cmd} — {hint}" for cmd, hint in _MENU_HINTS.items() if cmd in CUSTOMER_COMMANDS and (not bot.get("business_id") or BUSINESS_FLOW_COMMANDS[cmd][0] == "bookings@v1"))
    return "\n".join(lines)


def handle_customer_bot(ctx: TelegramCtx, *, user_id: str) -> ProposedAction:
    """Always returns an action: a customer bot never falls through to the owner brain."""
    session = getattr(getattr(ctx, "state", None), "session", None) or {}
    bot = session.get("customer_bot") if isinstance(session, dict) else {}
    bot = bot if isinstance(bot, dict) else {}
    cmd = str(ctx.cmd or "")
    args = str(ctx.args or "").strip()

    def pm(text: str, markup=None) -> ProposedAction:
        return propose_message(user_id=user_id, text=text, reply_markup=markup, callback_query_id=ctx.callback_query_id)

    data = str(getattr(ctx, "callback_data", "") or "")
    if data.startswith("bk:"):
        action = booking_callback(ctx, user_id, data, {}, {"callback_query_id": ctx.callback_query_id})
        if action is not None:
            return action
        return pm("Эта кнопка устарела.")
    if cmd == "/start" and args.startswith(("cpa_", "ecv_", "cpg_")):
        return booking_deeplink(ctx, user_id, args, {})
    route = BUSINESS_FLOW_COMMANDS.get(cmd)
    if route is not None:
        action, op, owner_only = route
        if owner_only:
            return pm("Эта команда доступна только владельцу в основном боте BusinesAIOS.")
        if trusted_sales_business_scope(ctx, owner=False) and action != "bookings@v1":
            return pm("Откройте раздел в основном боте BusinesAIOS: для этого бизнеса функция ещё не подключена.")
        if action == "partners@v1" and op in {"join", "message_in", "stop"}:
            if len(args) > 2000:
                return pm("Сообщение слишком длинное (максимум 2000 символов). Не сохранено.")
            return propose(action, {"user_id": user_id, "op": op, "arg": args,
                                   "channel": str(session.get("channel") or "telegram"),
                                   "source_chat_id": str(session.get("messaging_chat_id") or
                                                         session.get("telegram_chat_id") or
                                                         session.get("chat_id") or "")[:120],
                                   **trusted_sales_business_scope(ctx, owner=False),
                                   "source_message_key": str(session.get("transport_message_id") or
                                                             session.get("telegram_update_id") or "")[:120]})
        # P5-7: the customer bot's verified route pins the business (never stored owner selection)
        scope = trusted_sales_business_scope(ctx, owner=False) if action == "bookings@v1" else {}
        return propose(action, {"user_id": user_id, "op": op, "arg": args[:200], **scope})
    from core.ux.unified_messenger_menu import customer_booking_menu
    return pm(customer_menu_text(bot), customer_booking_menu())


__all__ = ["CUSTOMER_COMMANDS", "CUSTOMER_SOURCE", "customer_menu_text", "handle_customer_bot", "is_customer_session"]
