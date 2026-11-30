"""P1-28: «Роли команды» as buttons: employee -> role -> confirm -> admin_set_role@v1 -> readback."""

from __future__ import annotations

from core.policies.telegram.handlers.admin.roles_perms import ROLE_SESSION_KEY, handle_roles_perms, handle_roles_session
from core.policies.telegram.helpers import ProposedAction
from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding as decide

TEAM = {"team_roles": {"42": ["operator"], "77": []}}


def pm(**kw):
    return ProposedAction(action="send_message@v1", payload=kw)


def _buttons(result):
    return [b["callback_data"] for row in result.payload["reply_markup"]["inline_keyboard"] for b in row]


def test_menu_lists_staff_as_buttons_not_slash_commands():
    out = handle_roles_perms(make_ctx(callback_data="admin:roles:menu", is_admin=True, admin_metrics=TEAM), user_id="1", pm=pm)
    assert "/role_add" not in out.payload["text"]
    assert {"admin:roles:u:42", "admin:roles:u:77", "admin:roles:new"} <= set(_buttons(out))
    assert all(len(cb.encode()) <= 64 for cb in _buttons(out))


def test_pick_employee_role_confirm_then_governed_action():
    member = handle_roles_perms(make_ctx(callback_data="admin:roles:u:42", is_admin=True, admin_metrics=TEAM), user_id="1", pm=pm)
    assert "admin:roles:set:42:operator:0" in _buttons(member)  # current role can be removed
    assert "admin:roles:set:42:marketer:1" in _buttons(member)
    confirm = handle_roles_perms(make_ctx(callback_data="admin:roles:set:42:marketer:1", is_admin=True), user_id="1", pm=pm)
    assert confirm.action == "send_message@v1" and _buttons(confirm)[0] == "admin:roles:ok:42:marketer:1"
    ctx = make_ctx(callback_data="admin:roles:ok:42:marketer:1", callback_query_id="cq-1", is_admin=True)
    action, payload = decide(handle_roles_perms(ctx, user_id="1001", pm=pm), ctx)
    assert action == "admin_set_role@v1"  # the same governed action as /role_add (approvals unchanged)
    assert payload["target_user_id"] == "42" and payload["role"] == "marketer" and payload["enabled"] is True
    assert "admin:roles:u:42" in [b["callback_data"] for r in payload["notify_reply_markup"]["inline_keyboard"] for b in r]


def test_new_employee_via_session_and_guards():
    ctx = make_ctx(callback_data="admin:roles:new", is_admin=True)
    action, payload = decide(handle_roles_perms(ctx, user_id="1001", pm=pm), ctx)
    assert action == "set_user_setting@v1" and payload["value"] == {"stage": "await_user"}
    typed = make_ctx(text="555000", is_admin=True, settings={ROLE_SESSION_KEY: {"stage": "await_user"}})
    action, payload = decide(handle_roles_session(typed, user_id="1001", pm=pm), typed)
    assert action == "set_user_setting@v1" and payload["value"] == {}  # session closed
    assert "admin:roles:set:555000:owner:1" in [b["callback_data"] for r in payload["notify_reply_markup"]["inline_keyboard"] for b in r]
    bad = handle_roles_session(make_ctx(text="abc", is_admin=True, settings={ROLE_SESSION_KEY: {"stage": "await_user"}}),
                               user_id="1001", pm=pm)
    assert bad.action == "send_message@v1"
    assert handle_roles_session(make_ctx(text="555", is_admin=False, settings={ROLE_SESSION_KEY: {"stage": "await_user"}}),
                                user_id="1", pm=pm) is None
    denied = handle_roles_perms(make_ctx(callback_data="admin:roles:ok:42:admin:1", is_admin=False), user_id="1", pm=pm)
    assert denied.action == "send_message@v1"
    forged = handle_roles_perms(make_ctx(callback_data="admin:roles:ok:42:root:1", is_admin=True), user_id="1", pm=pm)
    assert forged.action == "send_message@v1"
