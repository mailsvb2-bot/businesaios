from __future__ import annotations

from core.policies.telegram.context import TelegramCtx
from core.users.roles import GRANTABLE_ROLES
from core.policies.telegram.helpers import ProposedAction, propose
from core.ux.telegram_keyboards import kb_back_main, kb_staff_menu

ROLE_PERM_COMMANDS = {"/role_add", "/role_del", "/perm_add", "/perm_del"}
ROLE_SESSION_KEY = "admin:roles_session"
_ROLE_TITLES = {"owner": "Владелец", "operator": "Оператор", "marketer": "Маркетолог", "admin": "Администратор"}
_MAX_UID = 20


def _uid(raw: str) -> str | None:
    value = str(raw or "").strip()
    return value if value.isdigit() and len(value) <= _MAX_UID else None


def _team(ctx: TelegramCtx) -> dict[str, list[str]]:
    metrics = ctx.admin_metrics if isinstance(ctx.admin_metrics, dict) else {}
    team = metrics.get("team_roles")
    return {str(k): [str(r) for r in v] for k, v in team.items()} if isinstance(team, dict) else {}


def _back(callback: str = "admin:roles:menu") -> dict:
    return {"inline_keyboard": [[{"text": "⬅️ Назад", "callback_data": callback}]]}


def _team_view(ctx: TelegramCtx, pm):
    team = _team(ctx)
    rows = [[{"text": f"👤 {uid} — {', '.join(_ROLE_TITLES.get(r, r) for r in roles) or 'без роли'}",
              "callback_data": f"admin:roles:u:{uid}"}] for uid, roles in sorted(team.items())[:15]]
    rows.append([{"text": "➕ Новый сотрудник", "callback_data": "admin:roles:new"}])
    rows.append([{"text": "⬅️ Назад", "callback_data": "admin:menu"}])
    text = ("👥 Роли команды\n\nВыберите сотрудника, затем роль. Изменение подтверждается "
            "и проходит через общий контур решений; смена роли может потребовать одобрения.")
    if not team:
        text += "\n\nСотрудников с ролями пока нет."
    return pm(text=text, reply_markup={"inline_keyboard": rows})


def _member_screen(ctx: TelegramCtx, uid: str) -> tuple[str, dict]:
    current = set(_team(ctx).get(uid, []))
    rows = []
    for role in ("owner", "operator", "marketer", "admin"):
        on = role in current
        rows.append([{"text": f"{'➖ Снять' if on else '➕ Дать'}: {_ROLE_TITLES[role]}",
                      "callback_data": f"admin:roles:set:{uid}:{role}:{0 if on else 1}"}])
    rows.append([{"text": "⬅️ К списку", "callback_data": "admin:roles:menu"}])
    roles = ", ".join(_ROLE_TITLES.get(r, r) for r in sorted(current)) or "нет"
    return f"👤 Сотрудник {uid}\nТекущие роли: {roles}\n\nВыберите изменение:", {"inline_keyboard": rows}


def _member_view(ctx: TelegramCtx, uid: str, pm):
    text, markup = _member_screen(ctx, uid)
    return pm(text=text, reply_markup=markup)


def _parse_change(data: str, prefix: str) -> tuple[str, str, bool] | None:
    parts = data.removeprefix(prefix).split(":")
    if len(parts) != 3 or parts[2] not in {"0", "1"} or parts[1] not in _ROLE_TITLES:
        return None
    uid = _uid(parts[0])
    return (uid, parts[1], parts[2] == "1") if uid else None


def handle_roles_session(ctx: TelegramCtx, *, user_id: str, pm) -> ProposedAction | None:
    """P1-28: the employee id typed after «➕ Новый сотрудник» opens the role picker."""
    if not (ctx.is_admin and isinstance(ctx.text, str) and ctx.text.strip() and not ctx.cmd):
        return None
    session = ctx.settings.get(ROLE_SESSION_KEY) if isinstance(ctx.settings, dict) else None
    if not isinstance(session, dict) or session.get("stage") != "await_user":
        return None
    raw = ctx.text.strip()
    if raw.lower() in {"cancel", "отмена"}:
        return propose("set_user_setting@v1", {"user_id": user_id, "key": ROLE_SESSION_KEY, "value": {},
                                               "notify_text": "Ок, отменено.", "notify_reply_markup": _back()})
    uid = _uid(raw)
    if uid is None:
        return pm(text="Нужен числовой Telegram ID сотрудника (или «отмена»).", reply_markup=_back())
    text, markup = _member_screen(ctx, uid)  # closes the session and opens the role picker in one effect
    return propose("set_user_setting@v1", {"user_id": user_id, "key": ROLE_SESSION_KEY, "value": {},
                                           "notify_text": text, "notify_reply_markup": markup})


def handle_roles_perms(ctx: TelegramCtx, *, user_id: str, pm) -> ProposedAction | None:
    data = str(ctx.callback_data or "")
    if ctx.cmd not in ROLE_PERM_COMMANDS and data not in {"admin:roles:menu", "admin:perms"} and not data.startswith("admin:roles:"):
        return None

    if not ctx.is_admin:
        return pm(text="Доступ запрещён.", reply_markup=kb_back_main())

    if ctx.callback_data == "admin:roles:menu":
        return _team_view(ctx, pm)
    if ctx.callback_data == "admin:perms":
        txt = (
            "👥 Роли команды\n\n"
            "Роли задаются событиями (канонично, без правки кода в рантайме).\n\n"
            "Команды:\n"
            "• /role_add <user_id> <role>  (role: admin|marketing)\n"
            "• /role_del <user_id> <role>\n\n"
            "• /perm_add <user_id> <perm>\n"
            "• /perm_del <user_id> <perm>\n"
        )
        return pm(text=txt, reply_markup=kb_staff_menu())

    if data == "admin:roles:new":
        return propose("set_user_setting@v1", {
            "user_id": user_id, "key": ROLE_SESSION_KEY, "value": {"stage": "await_user"},
            "callback_query_id": ctx.callback_query_id,
            "notify_text": "Отправьте числовой Telegram ID сотрудника одним сообщением (или «отмена»).",
            "notify_reply_markup": _back(),
        })
    if data.startswith("admin:roles:u:"):
        uid = _uid(data.removeprefix("admin:roles:u:"))
        return _member_view(ctx, uid, pm) if uid else pm(text="Некорректный сотрудник.", reply_markup=_back())
    if data.startswith("admin:roles:set:"):
        change = _parse_change(data, "admin:roles:set:")
        if change is None:
            return pm(text="Некорректный выбор.", reply_markup=_back())
        uid, role, enabled = change
        verb = "назначить" if enabled else "снять"
        return pm(text=f"Подтвердите: {verb} роль «{_ROLE_TITLES[role]}» сотруднику {uid}?", reply_markup={"inline_keyboard": [
            [{"text": "✅ Подтвердить", "callback_data": f"admin:roles:ok:{uid}:{role}:{int(enabled)}"}],
            [{"text": "✖️ Отмена", "callback_data": f"admin:roles:u:{uid}"}]]})
    if data.startswith("admin:roles:ok:"):
        change = _parse_change(data, "admin:roles:ok:")
        if change is None:
            return pm(text="Некорректный выбор.", reply_markup=_back())
        uid, role, enabled = change
        return propose("admin_set_role@v1", {
            "admin_id": user_id, "target_user_id": uid, "role": role, "enabled": enabled,
            "notify_text": (f"✅ Роль «{_ROLE_TITLES[role]}» {'назначена' if enabled else 'снята'}: {uid}.\n"
                            "Нажмите «Проверить», чтобы увидеть роли из журнала."),
            "notify_reply_markup": {"inline_keyboard": [[{"text": "🔄 Проверить", "callback_data": f"admin:roles:u:{uid}"}],
                                                        [{"text": "⬅️ К списку", "callback_data": "admin:roles:menu"}]]},
            "callback_query_id": ctx.callback_query_id,
        })
    if data.startswith("admin:roles:"):
        return pm(text="Неизвестное действие.", reply_markup=_back())

    parts = (ctx.args or "").split()
    if len(parts) < 2:
        return pm(
            text="Формат: /role_add <user_id> <role> [business_id] (или /perm_add <user_id> <perm>)",
            reply_markup=kb_staff_menu(),
        )

    target = parts[0].strip()
    item = " ".join(parts[1:]).strip()
    if not target.isdigit() or not item:
        return pm(text="Некорректные параметры.", reply_markup=kb_staff_menu())

    enabled = ctx.cmd in {"/role_add", "/perm_add"}
    if ctx.cmd.startswith("/role_") and parts[1].strip().lower() not in GRANTABLE_ROLES:
        return pm(text="Неизвестная роль: допустимо owner, operator, marketer, admin.",
                  reply_markup=kb_staff_menu())
    if ctx.cmd.startswith("/role_"):
        # P5-5: optional business_id binds the role to one business; the executor checks it is an
        # active Organization of this tenant (never trusted from text alone).
        item, business = parts[1].strip().lower(), (parts[2].strip() if len(parts) > 2 else "")
        return propose(
            "admin_set_role@v1",
            {
                "admin_id": user_id,
                "target_user_id": str(target),
                "role": str(item),
                "enabled": bool(enabled),
                **({"business_id": business} if business else {}),
                "notify_text": f"✅ Роль {'добавлена' if enabled else 'удалена'}: {item} для {target}" + (f" (бизнес {business})" if business else ""),
                "notify_reply_markup": kb_staff_menu(),
                "callback_query_id": ctx.callback_query_id,
            },
        )

    return propose(
        "admin_set_perm@v1",
        {
            "admin_id": user_id,
            "target_user_id": str(target),
            "perm": str(item),
            "enabled": bool(enabled),
            "notify_text": f"✅ Доступ {'добавлен' if enabled else 'удален'}: {item} для {target}",
            "notify_reply_markup": kb_staff_menu(),
            "callback_query_id": ctx.callback_query_id,
        },
    )
