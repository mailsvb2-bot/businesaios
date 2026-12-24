"""Telegram commands for event-sourced business flows -> DecisionCore actions.

One table, no logic: each command proposes exactly one action with an ``op``.
Owner-only commands require the business_manage permission.
"""

from __future__ import annotations

import re

from core.policies.telegram.context import TelegramCtx, trusted_sales_business_scope
from core.policies.telegram.helpers import ProposedAction, propose
from core.users.roles import cockpit_permission, has_permission


def _owner_routes(action: str, *commands: str, **aliases: str) -> dict[str, tuple[str, str, bool]]:
    """Owner commands default to the same operation name. Aliases specify the operation explicitly."""
    routes = {f"/{cmd}": (action, cmd, True) for cmd in commands}
    routes.update({f"/{cmd}": (action, op, True) for cmd, op in aliases.items()})
    return routes


BUSINESS_FLOW_COMMANDS: dict[str, tuple[str, str, bool]] = {
    **_owner_routes("bot_provisioning@v1", connect_bot="request", bot_status="status", cancel_bot="cancel",
        bot_secret="attach", verify_bot="verify", bot_disable="disable", bot_activate="activate",
        bot_revoke="revoke", bot_managed="managed_begin"),
    **_owner_routes("bookings@v1", "add_slot", "promote", "add_sessions", "edit_slot", "reschedule_slot",
        "event_schedule", "schedule", "announce", "event_promo", "attention", "ad_channels", "ad_channel",
        "setup_channel", "journey", "promotions", send_reminders="dispatch"),
    **_owner_routes("partners@v1", partner_add="add", partner_invite="invite", partner_send="send",
        partner_inbox="inbox", partners="rank", partner_quote="quote", partner_ai="ai_draft",
        partner_quotes="quotes", partner_approve="approve_quote", partner_reject="reject_quote",
        partner_status="status", partner_pitch="pitch", partner_ref="ref", partner_result="ref_result",
        partner_campaign="campaign", partner_email="email", partner_stats="stats"),
    **_owner_routes("offer_ladder@v1", ladder_add="add", ladder="show"),
    **_owner_routes("business_ops_summary@v1", "cockpit", "outcomes", "economics", ops="show", attribution="trace",
        revenue_journey="journey"),
    **_owner_routes("business_admin@v1", "programs", "setting", "customer_archive", "autopilot", "price", "pay", "refund",
        "approvals", "posts", "audit", "post_add", "post_schedule", "post_unschedule", "post_publish",
        "post_retire", "post_cancel", "approve", "reject", "revoke", "invites", "invite_new", "policy", "policy_draft",
        "policy_approve", "policy_revoke", "policy_check", "ad_draft", "ad_consent", "ad_edit", "directions",
        "direction", "direction_add", "direction_edit", "direction_goal", "direction_archive", "direction_restore",
        "offering_direction", "offering_rename", "offerings", "offering_add", "offering_retire", "offering_restore",
        "offering_process", "offering_process_purge", "commerce", "commerce_check", "commerce_expand", "formats",
        "format_on", "format_off", "profile", "profile_set", "profile_details", "profile_confirm", "ad_stats",
        "ad_report", "ad_creatives", "ad_trial", "ad_trials", "ad_trial_view", "ad_trial_apply", "xp_add",
        "xp_activate", "xp_bind", "xp_disable", "xp_attendance", "xp_feedback", "xp_value", "xp_uiii_config", "xp_uiii_status",
        "xp_uiii_key_add", "xp_uiii_key_revoke", "xp_uiii_allow", "xp_uiii_deny", payments="summary", resources="platform_resources", ads="ad_list",
        xp="xp_list"),
    **_owner_routes("event_series@v1", "warmup_days", "attendance", "followups", "landing", "visual",
        "visual_publish", "brand", "studio", "studio_note", "gen", "email_connect", "email_verify", "email_test", "adproject", "event_ads",
        series="preview", series_text="text", series_reset="reset", send_series="dispatch",
        new_event="wizard_start", event_place="place", event_create="pub_create", event_live="pub_live", events="pub_list",
        event_message="pub_message", event_send="pub_send", event_limits="pub_limits", event_notices="pub_notices", event_offer_set="pub_set_offer", event_paid="pub_paid",
        event_room_set="pub_target", event_schedule_view="pub_schedule", event_session_set="pub_session_set", event_session_remove="pub_session_remove", event_cancel="pub_cancel",
        event_asset="asset_set", event_asset_show="asset_show", event_asset_send="asset_send",
        event_visual_prep="stage_visual", event_content="content_mode", ad_spend_prepare="spend_prepare",
        ad_spend_consent="spend_consent", ad_spend_launch="spend_launch", ad_spend_stop="spend_stop",
        ad_spend_status="spend_status", ad_spend_sync="spend_sync", ad_spend_process="spend_process",
        ad_goal_preview="goal_preview", business_retire="retire", business_retire_confirm="retire_confirm",
        business_retire_cancel="retire_cancel", business_restore="restore", event_video="video"),
    **_owner_routes("sales_pipeline@v1", "retention", "reactivate", leads="list", lead_add="add", lead="event",
        lead_reopen="reopen", lead_next="next", lead_note="note", lead_assign="assign", lead_claim="claim",
        leads_handoff="handoffs", leads_closed="closed", lead_ai="ai", lead_card="card", leads_due="due",
        lead_followups="followup", lead_followup="followup_plan", lead_followup_cancel="followup_cancel",
        lead_optout="optout", send_followups="followup_dispatch", sales_business="business_pick",
        sales_legacy_claim="legacy_attribute"),
    # Public commands and the audited Direct cabinet routes retain explicit permissions.
    "/slots": ("bookings@v1", "list", False),
    "/book": ("bookings@v1", "book", False),
    "/my_bookings": ("bookings@v1", "mine", False),
    "/my_orders": ("bookings@v1", "orders_list", False),
    "/my_programs": ("bookings@v1", "programs_list", False),
    "/cancel_booking": ("bookings@v1", "cancel", False),
    "/me": ("bookings@v1", "home", False),
    "/delete_my_data": ("privacy_delete@v1", "request", False),
    "/partner_join": ("partners@v1", "join", False),
    "/partner_message": ("partners@v1", "message_in", False),
    "/partner_stop": ("partners@v1", "stop", False),
    "/link_channels": ("bookings@v1", "link_channels", False),
    "/promo_book": ("bookings@v1", "promo_book", False),
    "/offers_on": ("event_series@v1", "offers_on", False),
    "/offers_off": ("event_series@v1", "offers_off", False),
    "/event_register": ("event_series@v1", "pub_register", False),
    "/event_room": ("event_series@v1", "pub_room", False),
    "/event_leave": ("event_series@v1", "pub_leave", False),
    "/event_offers": ("event_series@v1", "pub_offers", False),
    "/event_allow": ("event_series@v1", "pub_allow", False),
    "/event_revoke": ("event_series@v1", "pub_revoke", False),
    "/event_offer": ("event_series@v1", "pub_offer", False),
    "/event_links": ("event_series@v1", "pub_links", False),
    "/event_verify": ("event_series@v1", "pub_verify", False),
    "/join": ("business_admin@v1", "join", False),
    "/ad_publish": ("business_admin@v1", "ad_publish", True),
    "/ad_targets": ("business_admin@v1", "ad_targets", True),
    "/ad_target": ("business_admin@v1", "ad_target", True),
    "/ad_campaign": ("business_admin@v1", "ad_campaign", True),
    "/ad_creative": ("business_admin@v1", "ad_creative", True),
    "/ad_video": ("business_admin@v1", "ad_video", True),
    "/ad_status": ("business_admin@v1", "ad_status", True),
}


def _referral_source(ctx):
    session = getattr(ctx.state, "session", None) or {}
    return {"source_chat_id": str(session.get("messaging_chat_id") or session.get("telegram_chat_id") or session.get("chat_id") or "")[:120], "channel": str(session.get("channel") or "telegram")}

def booking_deeplink(ctx, user_id, args, route):
    if args.startswith("cpg_"):
        return propose("bookings@v1", {"user_id": user_id, "op": "referral_open", "arg": args[:64], **trusted_sales_business_scope(ctx, owner=False), **_referral_source(ctx), **route})
    promo = args.startswith("cpa_")
    return propose("bookings@v1", {"user_id": user_id, "op": "promo_open" if promo else "channel_verify",
                                  "arg": args[:64 if promo else 200], **trusted_sales_business_scope(ctx, owner=False), **route})


def booking_callback(ctx, user_id, data, route, ack):
    if match := re.fullmatch(r"bk:ref:([a-f0-9]{12}):([a-f0-9]{20})", data):
        return propose("bookings@v1", {"user_id": user_id, "op": "referral_book", "arg": f"cpg_{match[1]}:{match[2]}", **trusted_sales_business_scope(ctx, owner=False), **_referral_source(ctx), **route, **ack})
    # Same scoped customer ingress and execution action as the booking menu.
    # The enrollment is only a selection, never an identity credential.
    if match := re.fullmatch(r"bk:(programs|orders):([0-9]{1,6})", data):
        return propose("bookings@v1", {"user_id": user_id, "op": match[1] + "_list", "arg": match[2],
                                       **trusted_sales_business_scope(ctx, owner=False), **route, **ack})
    if match := re.fullmatch(r"bk:program:([a-f0-9-]{36}):([0-9]{1,6})", data):
        return propose("bookings@v1", {"user_id": user_id, "op": "program_detail", "arg": f"{match[1]}:{match[2]}",
                                       **trusted_sales_business_scope(ctx, owner=False), **route, **ack})
    if match := re.fullmatch(r"bk:done:([a-f0-9-]{36}):([0-9]{1,3}):([0-9]{1,6})", data):
        return propose("bookings@v1", {"user_id": user_id, "op": "program_complete", "arg": f"{match[1]}:{match[2]}:{match[3]}",
                                       **trusted_sales_business_scope(ctx, owner=False), **route, **ack})
    match = re.fullmatch(r"bk:(?:(home)|(list|mine):([0-9]{1,6})|(book|cancel|confirm):([a-f0-9]{20}))", data)
    if not match:
        return None
    home, view, page, verb, token = match.groups()
    op = "home" if home else view or ("cancel" if verb == "confirm" else verb)
    arg = "" if home else "page:" + page if view else ("preview:" if verb == "cancel" else "pick:") + token
    return propose("bookings@v1", {"user_id": user_id, "op": op, "arg": arg,
                                   **trusted_sales_business_scope(ctx, owner=False), **route, **ack})



def handle_business_flow_routes(ctx: TelegramCtx, *, user_id: str) -> ProposedAction | None:
    session = getattr(getattr(ctx, "state", None), "session", None) or {}
    if session.get("source") == "external_product_webhook":  # pre-authenticated HTTP ingress
        return propose("business_admin@v1", {"user_id": user_id, "op": "xp_ingest", "arg": "",
                                             "connector_id": str(session.get("connector_id") or "")[:64],
                                             "raw_body": str(session.get("raw_body") or "")[:65536],
                                             "headers": dict(session.get("headers") or {}),
                                             **({"business_id": session["xp_business_id"]} if session.get("xp_business_id") else {})})  # fmt: skip
    if session.get("source") == "public_business_form":  # validated website form of one business
        return propose("sales_pipeline@v1", {"user_id": user_id, "op": "web_lead", "arg": "", "business_id": str(session["web_business_id"]),
                                             "form": dict(session["web_form"])})
    if session.get("source") == "privacy_export_page":  # one-time link opened by the person it was issued to
        return propose("privacy_export@v1", {"user_id": user_id, "op": "download", "arg": str(session["export_key"])[:64]})
    if session.get("source") == "managed_bot_update":  # Bot API managed_bot update, not user text
        mb = session.get("managed_bot") or {}
        arg = f"{str(mb.get('bot_id') or '')[:20]} {str(mb.get('username') or '')[:64]}"
        return propose("bot_provisioning@v1", {"user_id": user_id, "op": "managed_event", "arg": arg})
    data = str(getattr(ctx, "callback_data", "") or "")
    cbq = str(getattr(ctx, "callback_query_id", "") or "").strip()
    ack = {"callback_query_id": cbq} if cbq else {}  # stop the Telegram button spinner
    native = {"channel": session["channel"]} if session.get("channel") in {"vk", "max"} else {}
    ack.update(native)
    # Participant actions carry the inbound channel even when it cannot yet support this journey.
    event_route = {"channel": str(session["channel"])} if session.get("channel") not in (None, "", "telegram") else {}
    from contracts.messaging_channels import private_event_recipient
    account, inbound_channel = session.get("verified_provider_account_id"), session.get("channel")
    if account and (inbound_channel == "max" or session.get("chat_id") == private_event_recipient(inbound_channel, user_id, account)):
        event_route = {"channel": inbound_channel, "provider_account_id": str(account)}
    booking_route = {"channel": str(session["channel"]), "provider_account_id": str(session.get("verified_provider_account_id") or "")} if session.get("channel") not in (None, "", "telegram") else {}
    if data.startswith("bk:"):
        return booking_callback(ctx, user_id, data, booking_route, ack)
    if re.fullmatch(r"pev:(?:(live|schedule|room|links|offers|revoke|leave|cancel|leave_yes|cancel_yes):[a-zA-Z0-9_-]{32}|"
                    r"limits:[a-zA-Z0-9_-]{32}(?::(?:all|[1-4]|telegram|vk|max):[0-9]{1,9})?|"
                    r"send:[a-zA-Z0-9_-]{32}:[a-f0-9]{20}|(?:allow|offer):[a-zA-Z0-9_-]{32}:[a-f0-9]{16})", data):
        _, verb, slug = data.split(":", 2)
        slug = slug.replace(":", "|")
        owner = verb in {"live", "schedule", "limits", "send", "cancel", "cancel_yes"}
        if owner and not has_permission(ctx, "business_manage"):
            return None
        return propose("event_series@v1", {"user_id": user_id, "op": "pub_" + verb, "arg": slug, **trusted_sales_business_scope(ctx, owner=owner), **ack, **(event_route if not owner else {})})
    if re.fullmatch(r"eap:p:[a-f0-9-]{36}:[0-9]{1,9}:(square|feed|story|landscape)", data) and has_permission(ctx, "business_manage"):
        return propose("event_series@v1", {"user_id": user_id, "op": "adproject", "arg": "preview " + data[6:].replace(":", " | "),
                                           **trusted_sales_business_scope(ctx), **ack})
    if re.fullmatch(r"eap:ad:[a-f0-9-]{36}", data) and has_permission(ctx, "business_manage"):
        return propose("business_admin@v1", {"user_id": user_id, "op": "ad_creative", "arg": "layout:" + data[7:], **trusted_sales_business_scope(ctx), **ack})
    if re.fullmatch(r"eap:(create:addraft_[a-f0-9]{16}|show:[a-f0-9-]{36}|list:[0-9]{1,6})", data) and has_permission(ctx, "business_manage"):
        return propose("event_series@v1", {"user_id": user_id, "op": "adproject", "arg": data[4:].replace(":", " "),
                                           **trusted_sales_business_scope(ctx), **ack})
    if re.fullmatch(r"cpp:(?:view:pub_[a-f0-9]{16}|(?:publish|unschedule|schedule_help|cancel_confirm|cancel):pub_[a-f0-9]{16}:v[0-9]{1,9}|page:[0-9]{1,4})", data) and has_permission(ctx, "business_manage"):
        _, verb, arg = data.split(":", 2)
        return propose("business_admin@v1", {"user_id": user_id, "op": "posts" if verb in {"view", "page"} else "post_" + verb,
                                             "arg": f"page:{arg}" if verb == "page" else arg.replace(":", " "), **trusted_sales_business_scope(ctx), **ack})
    if data.startswith("prg:") and has_permission(ctx, "business_manage"):
        if re.fullmatch(r"prg:(list(:[0-9]{1,6})?|(open|publish|archive|view|up|down|remove|delete):[a-f0-9-]{36}:[0-9]{1,9}(:[0-9]{1,3})?)", data):
            arg = data[4:].replace(":", " ", 2).replace(":", " | ")
            return propose("business_admin@v1", {"user_id": user_id, "op": "programs", "arg": arg,
                                                 **trusted_sales_business_scope(ctx), **ack})
        return None
    if data.startswith(("cps:", "cpg:")) and has_permission(ctx, "business_manage"):
        if data == "cps:open":
            op, arg = "studio", ""
        elif re.fullmatch(r"cp[sg]:[a-z0-9_]{1,22}:[a-f0-9-]{36}", data):
            prefix, verb, rid = data.split(":")
            if prefix == "cpg" and verb not in {"submit", "refresh", "receive"}:
                return None
            op, arg = ("gen", f"{verb} {rid}") if prefix == "cpg" else ("studio", f"@{verb} {rid}")
        else:
            return None
        return propose("event_series@v1", {"user_id": user_id, "op": op, "arg": arg,
                                           **trusted_sales_business_scope(ctx), **ack})
    if data.startswith("cpb:") and has_permission(ctx, "business_manage"):
        if data == "cpb:open" or re.fullmatch(r"cpb:(apply|cancel|font:[a-z_]{1,12}):[a-f0-9]{20}", data):
            arg = "" if data == "cpb:open" else data[4:].replace(":", " ")
            return propose("event_series@v1", {"user_id": user_id, "op": "brand", "arg": arg,
                                               **trusted_sales_business_scope(ctx), **ack})
        return None
    if data.startswith("xp:") and has_permission(ctx, "business_manage"):
        parts = data.split(":")
        scope = trusted_sales_business_scope(ctx)
        if not scope:
            return None
        op = {"list": "xp_list", "help": "xp_list", "status": "xp_uiii_status",
              "activate": "xp_activate", "disable": "xp_disable"}.get(parts[1])
        cid = parts[2] if len(parts) == 3 else ""
        if op and len(parts) <= 3 and (not cid or re.fullmatch(r"xp_[a-zA-Z0-9_-]{1,40}", cid)):
            return propose("business_admin@v1", {"user_id": user_id, "op": op, "arg": cid, **scope, **ack})
        return None
    if data.startswith("cpm:") and has_permission(ctx, cockpit_permission(data)):
        return propose("business_ops_summary@v1", {"user_id": user_id, "op": "cockpit", "arg": data[:120], **trusted_sales_business_scope(ctx), **ack})
    if data.startswith("cpe:") and has_permission(ctx, "operations"):
        return propose("event_series@v1", {"user_id": user_id, "op": "wizard", "arg": data[:64], **ack, **trusted_sales_business_scope(ctx)})
    args = str(ctx.args or "").strip()
    if ctx.cmd == "/accountreview":
        if session.get("channel") != "telegram" or str(session.get("telegram_chat_id") or session.get("chat_id") or "") != user_id:
            return propose("send_message@v1", {"user_id": user_id, "text": "Подтверждение доступно только в личном чате с основным ботом."})
        return propose("business_admin@v1", {"user_id": user_id, "op": "account_review", "arg": args[:640]})
    if ctx.cmd == "/customers" and has_permission(ctx, "customers"):  # donor search_customers: id-fragment search screen
        q = re.sub(r"[^0-9A-Za-z_-]", "", args)[:40]
        return propose(
            "business_ops_summary@v1",
            {"user_id": user_id, "op": "cockpit", "arg": f"cpm:customers:{q}" if q else "cpm:customers",
             **trusted_sales_business_scope(ctx)},
        )
    if ctx.cmd == "/start" and args.startswith(("cpa_", "ecv_", "cpg_")):
        return booking_deeplink(ctx, user_id, args, booking_route)
    if ctx.cmd == "/delete_my_data" and session.get("channel") not in (None, "", "telegram"):
        return None  # External identities require verified account linkage before erasure.
    route = BUSINESS_FLOW_COMMANDS.get(str(ctx.cmd or ""))
    if route is None:
        if session.get("attachment") and not ctx.cmd and not str(session.get("text") or "").strip() and has_permission(ctx, "business_manage"):
            return propose("send_message@v1", {"user_id": user_id, "text": str(session.get("attachment_help") or "")[:1000]})
        return None
    action, op, owner_only = route
    if op == "home" and has_permission(ctx, "business_read"):
        op = "home_owner"  # owner /me also shows the client journey
    if owner_only and not has_permission(ctx, "business_manage"):
        return None
    cap = 2400 if op in {"message_in", "send"} else (1200 if op in {"event_schedule", "quote", "ai_draft"} else 200)
    if op in {"adproject", "asset_set", "pub_message", "pub_set_offer", "pub_target", "pub_create", "pub_session_set", "post_add", "profile_details", "profile_set", "ad_draft", "ad_edit", "ad_trial", "direction_add",
              "direction_edit", "offering_add", "offering_rename", "policy_draft", "text", "ad_stats"}:
        cap = 4096
    if op.startswith("xp_uiii_") and len(args) > cap:
        return None  # Reject rather than silently truncate public keys or rights.
    scoped = op.startswith(("ad_", "xp_", "post")) or op in {"adproject", "approvals", "approve", "reject", "revoke"}
    scope = trusted_sales_business_scope(ctx) if action in {"sales_pipeline@v1", "business_ops_summary@v1"} or scoped else {}
    if action in {"partners@v1", "offer_ladder@v1"}:
        scope = trusted_sales_business_scope(ctx, owner=owner_only)
    if action == "bookings@v1":  # P5-7: owner ops may use the stored selection; customer ops verified ingress only
        scope = trusted_sales_business_scope(ctx, owner=owner_only or op == "home_owner")
        scope.update(booking_route)
    if op == "programs" or action == "event_series@v1" and op in {"brand", "studio", "studio_note", "stage_visual", "gen", "content_mode"}:
        scope = trusted_sales_business_scope(ctx)
        cap = 2400 if op == "programs" else 800
    if action == "event_series@v1" or op in {"setting", "ai_draft"} or action == "business_admin@v1" and owner_only:
        scope = trusted_sales_business_scope(ctx, owner=owner_only)
    if action in {"event_series@v1", "business_admin@v1"}:
        scope.update(event_route if action == "event_series@v1" and op.startswith("pub_") and not owner_only else native)
    if len(args) > cap and (owner_only or op.startswith("pub_")):
        return propose("send_message@v1", {"user_id": user_id, "text": f"Сократите сообщение до {cap} символов."})
    partner_source = ({"channel": str(session.get("channel") or "telegram"),
                       "source_message_key": str(session.get("transport_message_id") or session.get("telegram_update_id") or "")[:120],
                       "source_chat_id": str(session.get("messaging_chat_id") or session.get("telegram_chat_id") or session.get("chat_id") or "")[:120]}
                      if action == "partners@v1" and op in {"join", "message_in", "stop", "send", "invite", "inbox"} else {})
    attached = {"attachment": dict(session["attachment"])} if session.get("attachment") and op in {"programs", "ad_creative", "ad_video", "asset_set"} else {}
    return propose(action, {"user_id": user_id, "op": op, "arg": str(ctx.args or "").strip()[:cap],
                            **scope, **partner_source, **attached})


# --- «Продажи» as buttons (P1-16/20) ---
# «Продажи» as buttons: the same sales_pipeline@v1 ops as /leads, /lead_add, ...
#
# Owner-only direct actions or one-shot text input bound to a stable lead ID.
SALES_INPUT_KEY = "sales:input"
SESSION_TTL_MS = 10 * 60 * 1000
_LEAD_ID = re.compile(r"^lead_[0-9a-f]{16}$")
LIST_BUTTONS = {  # callback -> sales_pipeline op (same as the command)
    "sales:menu": "list", "sales:leads": "list", "sales:due": "due", "sales:followups": "followup",
    "sales:handoffs": "handoffs", "sales:closed": "closed",
}
LEAD_BUTTONS = {"ai": "ai", "claim": "claim", "card": "card", "take": "assign", "followup": "followup", "followup_cancel": "followup_cancel"}  # sales:do:<op>:<lead_id>
INPUT_PROMPTS = {  # sales:in:<op>[:<lead_id>] -> prompt
    "add": "➕ Новый лид. Отправьте одним сообщением: Имя | источник\nНапример: Анна | Instagram",
    "note": "📝 Напишите текст заметки к лиду.",
    "followup_plan": "✉️ Введите задержку и текст: 24 | Добрый день! (1, 24 или 72 ч). Это план, не отправка.",
    "next": "⏰ Следующий шаг. Отправьте: ГГГГ-ММ-ДД ЧЧ:ММ | что сделать\nНапример: 2027-01-20 10:00 | позвонить",
    "assign": "👤 Отправьте ID участника команды (см. /team) или «-», чтобы снять ответственного.",
}


def _allowed(ctx: TelegramCtx) -> bool:  # same RBAC as the owner-only /lead* commands
    return has_permission(ctx, "sales") and has_permission(ctx, "business_manage")


def _op(ctx: TelegramCtx, user_id: str, op: str, arg: str = "", **extra) -> ProposedAction:
    return propose("sales_pipeline@v1", {"user_id": user_id, "op": op, "arg": arg[:200],
                                        **extra, **trusted_sales_business_scope(ctx)})


def _setting(ctx: TelegramCtx, user_id: str, value: dict, text: str, markup: dict | None = None) -> ProposedAction:
    payload = {"user_id": user_id, "key": SALES_INPUT_KEY, "value": value, "notify_text": text}
    if markup:
        payload["notify_reply_markup"] = markup
    if ctx.callback_query_id:
        payload["callback_query_id"] = str(ctx.callback_query_id)
    return propose("set_user_setting@v1", payload)


def _session(ctx: TelegramCtx) -> dict:
    raw = ctx.settings.get(SALES_INPUT_KEY) if isinstance(ctx.settings, dict) else None
    if not isinstance(raw, dict) or str(raw.get("op") or "") not in INPUT_PROMPTS:
        return {}
    expires = raw.get("expires_ms")
    now = int(getattr(ctx.state, "timestamp_ms", 0) or 0)
    if not isinstance(expires, int) or now <= 0 or now > expires:
        return {}
    lead = str(raw.get("lead_id") or "")
    if lead and not _LEAD_ID.fullmatch(lead):
        return {}
    return {"op": str(raw["op"]), "lead_id": lead}


def _input_arg(op: str, lead: str, text: str) -> str:
    if op == "add":
        return text
    if op == "assign":
        return f"{lead} {text.split()[0] if text.split() else ''}".strip()
    return f"{lead} | {text}"


def handle_sales_buttons(ctx: TelegramCtx, *, user_id: str) -> ProposedAction | None:
    data = str(ctx.callback_data or "")
    if data.startswith("sales:"):
        if not _allowed(ctx):
            return None  # router RBAC already answered; never leak sales data
        if data in LIST_BUTTONS:
            return _op(ctx, user_id, LIST_BUTTONS[data])
        parts = data.split(":")
        if parts[1:2] == ["biz"]:
            if len(parts) == 2:
                return _op(ctx, user_id, "business_pick")
            if len(parts) == 3 and re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", parts[2]):
                return _op(ctx, user_id, "business_select", parts[2])
            return None
        if len(parts) == 4 and parts[1] == "do" and parts[2] in LEAD_BUTTONS and _LEAD_ID.fullmatch(parts[3]):
            # «Взять в работу» = /lead_assign <lead> <me>; the executor checks team membership.
            arg = f"{parts[3]} {user_id}" if parts[2] == "take" else parts[3]
            return _op(ctx, user_id, LEAD_BUTTONS[parts[2]], arg)
        if parts[1:2] == ["in"] and len(parts) in (3, 4) and parts[2] in INPUT_PROMPTS:
            lead = parts[3] if len(parts) == 4 else ""
            if (parts[2] == "add") == bool(lead) or (lead and not _LEAD_ID.fullmatch(lead)):
                return None
            now = int(getattr(ctx.state, "timestamp_ms", 0) or 0)
            return _setting(ctx, user_id, {"op": parts[2], "lead_id": lead, "expires_ms": now + SESSION_TTL_MS},
                            INPUT_PROMPTS[parts[2]] + "\n\nОтмена — кнопкой ниже или словом «отмена».",
                            {"inline_keyboard": [[{"text": "✖️ Отмена", "callback_data": "sales:cancel"}]]})
        if data == "sales:cancel":
            return _setting(ctx, user_id, {}, "Ок, отменено.",
                            {"inline_keyboard": [[{"text": "💰 Продажи", "callback_data": "sales:menu"}]]})
        return None
    text = str(ctx.text or "").strip()
    if data or ctx.cmd or not text:
        return None
    session = _session(ctx)
    if not session or not _allowed(ctx):
        return None
    if text.casefold() in {"отмена", "cancel"}:
        return _setting(ctx, user_id, {}, "Ок, отменено.")
    return _op(ctx, user_id, session["op"], _input_arg(session["op"], session["lead_id"], text), input_session=True)


__all__ = ["BUSINESS_FLOW_COMMANDS", "SALES_INPUT_KEY", "handle_business_flow_routes", "handle_sales_buttons"]


def handle_clientplatform_callbacks(ctx: TelegramCtx, *, user_id: str, pm) -> ProposedAction | None:
    """Single client-platform callback adapter into canonical business-flow actions."""
    from dataclasses import replace

    from core.ux.telegram_keyboards import kb_back_main
    from core.ux.unified_messenger_menu import connect_business_view

    if ctx.callback_data == "cp:section:connect":
        meta = getattr(ctx.state, "meta", None)
        links = meta.get("operator_links", {}) if isinstance(meta, dict) else {}
        url = links.get("onboarding_url", "") if isinstance(links, dict) else ""
        product = getattr(ctx.state, "product", None)
        business_id = product.get("business_id", "") if isinstance(product, dict) else ""
        text, markup = connect_business_view(
            onboarding_url=str(url), bound_business_id=str(business_id),
            show_binding=bool(ctx.is_admin),
        )
        return pm(text=text, reply_markup=markup)

    # Inline approval callbacks only propose the same canonical partner action
    # as /partner_approve; callback data never supplies authority or budget.
    if str(ctx.callback_data or "").startswith(("cp:partner:approve:", "cp:partner:reject:")):
        if not ctx.is_admin:
            return pm(text="Доступ к согласованию партнёрства запрещён.", reply_markup=kb_back_main())
        action_name, _, quote_id = str(ctx.callback_data).removeprefix("cp:partner:").partition(":")
        if (action_name not in {"approve", "reject"} or len(quote_id) != 27
                or not quote_id.startswith("pq_")
                or any(ch not in "0123456789abcdef" for ch in quote_id[3:])):
            return pm(text="Некорректное предложение.", reply_markup=kb_back_main())
        target = "/partner_approve" if action_name == "approve" else "/partner_reject"
        route_ctx = replace(ctx, cmd=target, args=quote_id, callback_data="")
        outcome = handle_business_flow_routes(route_ctx, user_id=str(user_id))
        if outcome is None:
            raise RuntimeError("partners_canonical_approval_owner_missing")
        return replace(outcome, payload={
            **outcome.payload,
            **({"callback_query_id": ctx.callback_query_id} if ctx.callback_query_id else {}),
        })

    # Only these read operations can be opened from owner navigation.
    targets = {"cp:section:customers": ("customers", "cpm:customers"), "cp:section:sales": ("sales", "/leads"),
               "cp:section:ad-channels": ("marketing", "/ad_channels"), "cp:partner:quotes": ("business_manage", "/partner_quotes"),
               "cp:partner:rank": ("business_manage", "/partners"), "cp:partner:inbox": ("business_manage", "/partner_inbox")}
    targets.update({f"cp:section:{cmd}": ("business_manage", f"/{cmd}") for cmd in (
        "profile", "directions", "formats", "offerings", "invites", "commerce", "xp", "policy", "approvals", "audit",
        "events", "posts", "ads", "adproject", "ad_trials", "ad_report", "partners", "promotions", "ops", "attention", "journey", "outcomes",
        "economics", "revenue_journey", "retention")})
    if ctx.callback_data in targets:
        permission, target = targets[ctx.callback_data]
        if not has_permission(ctx, permission):
            return pm(text="Доступ к данным бизнеса запрещён.", reply_markup=kb_back_main())
        route_ctx = (replace(ctx, callback_data=target) if target.startswith("cpm:") else
                     replace(ctx, callback_data="", cmd=target, args=""))
        outcome = handle_business_flow_routes(route_ctx, user_id=str(user_id))
        if outcome is None:
            return pm(text="Раздел недоступен для этой роли.", reply_markup=kb_back_main())
        ack = {"callback_query_id": ctx.callback_query_id} if ctx.callback_query_id else {}
        return replace(outcome, payload={**outcome.payload, **ack})
    return None
