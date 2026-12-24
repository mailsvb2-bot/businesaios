"""Handlers for event-sourced business flows (application.business_flows).

Delivery-dependent transitions require a receipt. A webinar command and its
outbound acknowledgement have independent lifecycles on moderated channels.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import Any

from application.business_flows import bookings as bk
from application.business_flows import bot_provisioning as botprov
from application.business_flows import ladder as ld
from application.business_flows import native_channels as nc
from application.business_flows import partners as pt
from application.business_flows import projection
from application.business_flows.projection import bookings_facts, flow_payloads, flow_rows, scoped_flow_events
from application.organization.registry import business_timezone

# isort: split
# Business access and scoped sales operations
from application.business_flows import admin as ad
from application.business_flows import followup_execution
from application.business_flows import sales as sl
from application.business_flows import sales_ai as sa
from application.organization.registry import active_businesses
from core.admin import roles_read_model as rr
from runtime.execution.context import current_execution_business_id
from runtime.handler_impl.core.payloads import require_mapping, required_str
from runtime.handler_impl.domains import admin_ops, public_event_ops
from runtime.handler_impl.domains import business_catalog_ops as catalog_ops
from runtime.handler_impl.domains.admin_ops import _ads, member_businesses, render_admin_analytics
from runtime.handlers.delivery_contract import delivery_kwargs

# Backward-compatible import; the only implementation is native_channels.messenger_connections.
_messenger_connections = nc.messenger_connections


def send_tracked(body, effects, env, *, text: str, event_type: str | None, event_payload: dict[str, Any] | None, ok: bool = True,
    reason: str = "", to_user_id: str | None = None, reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tenant_id = required_str(body, "tenant_id")
    user_id = to_user_id or required_str(body, "user_id")
    tracked = dict(event_payload or {}) if event_type else None
    # Answer the button callback once, on the first message of this handler run.
    cbq = body.pop("callback_query_id", None) if isinstance(body, dict) else None
    if tracked is not None:
        tracked.update(tenant_id=tenant_id, user_id=user_id)
        # Business-scoped facts for multi-business views (sales; bookings with P5-7); legacy facts never migrate silently.
        if (event_type in scoped_flow_events() or event_type == "event_series@v1") and str(body.get("business_id") or "").strip():
            tracked["business_id"] = str(body["business_id"]).strip()
    public_event = str(body.get("op") or "") in public_event_ops.PUB_OPS
    native_booking = bool(body.get("_booking_native"))
    if native_booking or public_event and body.get("channel") == "max":
        tracked = {**(tracked or {}), "_provider_native": ({"provider_account_id": body["provider_account_id"],
            **({"chat_id": ""} if body["channel"] == "max" else {"peer_id": user_id} if body["channel"] == "vk" else {})} if native_booking else {"chat_id": ""})}
    if body.get("_program_customer_reply"):
        tracked = {**(tracked or {}), "_program_customer_reply": body["_program_customer_reply"]}
    if native_booking and body.get("_booking_notice"):
        tracked["_provider_booking_notice"] = body["_booking_notice"]
    if tracked and tracked.get("step") == "reminder_sent" and body.get("channel") in {"vk", "max"}:
        tracked["_provider_booking_reminder"] = {key: tracked[key] for key in ("slot_id", "customer_id", "minutes", "revision")}
    delivery = effects.send_message(
        decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
        tenant_id=tenant_id, user_id=user_id, text=text,
        reply_markup=reply_markup, track_event_type=event_type, track_payload=tracked,
        **({"business_id": body["business_id"]} if (public_event or native_booking) and body.get("business_id") else {}),
        **({"callback_query_id": str(cbq)} if cbq else {}),
        **delivery_kwargs(body),
    )
    return admin_ops._card_outcome(delivery=delivery, ok=ok, reason=reason)


def _flow_send(kind, body, effects, env, text, change=None, markup=None):
    return send_tracked(body, effects, env, text=text, event_type=kind if change else None, event_payload=change, reply_markup=markup)


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def _booking_gate(body, effects, env, event_store, op):
    return admin_ops._bookings_business_gate(body, effects, env, event_store=event_store, op=op,
        send=partial(send_tracked, body, effects, env, event_type=None, event_payload=None))


def handle_bookings(payload, effects, env, *, event_store, now_ms: int | None = None, organization_idempotency_path=None):
    """Booking state and due reminders use one canonical facts owner."""

    body = require_mapping(payload or {})
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    op, arg, now = str(body.get("op") or "list"), str(body.get("arg") or "").strip(), now_ms or _now_ms()
    channel = str(body.get("channel") or "telegram")
    if op in {"referral_open", "referral_book"}:
        return catalog_ops.partner_referral_landing(body, effects, env, event_store, op, arg, now,
            send=partial(_flow_send, "bookings@v1", body, effects, env))
    try:
        if channel in {"line", "viber", "instagram", "messenger"} and op in catalog_ops.CUSTOMER_PROGRAM_OPS:
            if not (projection.bookings_business_scope_required() and body.get("business_id") and body.get("provider_account_id")):
                raise ValueError("program_private_identity_unverified")
            body.update(_booking_native=True, channel_policy=None)
            customer_id = user_id  # only the CRM's active identity owner can resolve the actual customer
        else:
            customer_id = user_id if op == "channel_verify" and channel == "telegram" else bk.booking_customer_key(user_id, channel, str(body.get("provider_account_id") or ""))
        if channel != "telegram":
            if not (projection.bookings_business_scope_required() and body.get("business_id") and op in {"list", "book", "mine", "cancel", "home", "promo_open", "promo_book", "link_channels", "channel_verify", *catalog_ops.CUSTOMER_PROGRAM_OPS}):
                raise ValueError("booking_native_scope_required")
            body.update(_booking_native=True, channel_policy=None)
    except ValueError as exc:
        return {"ok": False, "status": "blocked", "reason": str(exc)}
    if gate := _booking_gate(body, effects, env, event_store, op):
        return gate
    if op in catalog_ops.CUSTOMER_PROGRAM_OPS:
        return admin_ops.customer_program_reply(body, op, arg, env, event_store=event_store,
            idempotency_path=organization_idempotency_path, send=partial(send_tracked, body, effects, env, event_type=None, event_payload=None))
    raw = flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1")
    facts = bookings_facts(raw, business_id=str(body.get("business_id") or ""), strict_scope=op in {"journey", "home_owner"} and bool(body.get("business_id")))  # owner journey never mixes selected businesses
    slots = bk.replay(facts)
    if op in {"dispatch", "attention"} or channel != "telegram":
        facts = catalog_ops.reconcile_native_reminders(body, effects, env, slots, facts, now, None if op in {"dispatch", "attention"} else customer_id)
    open_slots = bk.upcoming(slots, now_ms=now, status="open")
    mine = bk.upcoming(slots, now_ms=now, status="booked", customer_id=customer_id)
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))  # P5-3
    if op == "dispatch":
        return catalog_ops.dispatch_booking_reminders(partial(_participant_send, body, effects, env), partial(send_tracked, body, effects, env), body, effects, env, bk, slots, facts, now, tz)
    done = partial(catalog_ops.booking_reply, partial(_flow_send, "bookings@v1", body, effects, env), body, effects, env, event_store)

    if op in catalog_ops.PROMO_OPS | catalog_ops.CHANNEL_OPS | catalog_ops.PANEL_OPS | catalog_ops.EVENT_OPS:
        try:
            if op in catalog_ops.PROMO_OPS:
                return catalog_ops._promotions(done, bk, op, arg, now, slots, facts, user_id=customer_id, tenant_id=tenant_id, event_store=event_store, tz=tz)
            if op in catalog_ops.CHANNEL_OPS:
                return catalog_ops._event_channels(done, bk, op, arg, now, slots, facts,
                    user_id=customer_id, platform=str(body.get("platform") or channel), tz=tz)
            if op in catalog_ops.PANEL_OPS:
                return catalog_ops._panels( lambda text, _ch: done(text), bk, op, arg, now, slots, facts, tenant_id=tenant_id, event_store=event_store, business_id=str(body.get("business_id") or ""), tz=tz,
                )
            return catalog_ops._events(done, partial(_participant_send, body, effects, env),
                bk, op, arg, now, slots, tz=tz)
        except ValueError as exc:
            marker = "📣" if op in catalog_ops.PROMO_OPS else "🔗" if op in catalog_ops.CHANNEL_OPS else "📅"
            return done(f"{marker} Не получилось: {bk.booking_error(exc, owner=op in catalog_ops.EVENT_OPS)}")
    from core.ux.unified_messenger_menu import customer_booking_home, customer_booking_menu
    menu = customer_booking_menu()
    ref = partial(bk.selection_ref, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""), customer_id=customer_id)
    chosen, early = catalog_ops.booking_choice(op, arg, open_slots, mine, ref=ref, menu=menu, done=done, tz=tz)
    if early is not None:
        return early
    markup = menu if op in {"book", "cancel", "home", "home_owner"} else None
    try:
        if op == "add_slot":
            change = catalog_ops._slot_with_offering(bk, arg, now, tenant_id=tenant_id, event_store=event_store, tz=tz)
            text = f"📅 Слот открыт: {bk.fmt(bk.replay([change])[change['slot_id']], tz)}"
        elif op == "book":
            change = bk.book(slots, chosen, customer_id=customer_id, now_ms=now)
            text = f"✅ Вы записаны: {bk.fmt(chosen, tz)}\nНапомню {', '.join(l for _, l in bk.REMINDER_OFFSETS_MIN)} до начала."
        elif op == "cancel":
            change = bk.cancel(chosen, customer_id=customer_id, now_ms=now)
            text = f"❎ Запись отменена: {bk.fmt(chosen, tz)}"
        elif op in ("home", "home_owner"):
            change = None
            nxt = f"Ближайшая запись: {bk.fmt(mine[0], tz)}" if mine else "Записей пока нет."
            text = customer_booking_home(next_booking=nxt, open_count=len(open_slots))
            if op == "home_owner":
                text += admin_ops._bookings_quarantine_note(raw, facts is raw, tenant_id=tenant_id, actor=user_id, event_store=event_store)
                text += catalog_ops._owner_journey(bk, slots, tenant_id=tenant_id, event_store=event_store, business_id=str(body.get("business_id") or ""), now=now)
        else:
            change = None
            rows = mine if op == "mine" else open_slots
            raw_page = arg.removeprefix("page:") if arg.startswith("page:") else "0"
            if not raw_page.isascii() or not raw_page.isdigit() or len(raw_page) > 6:
                return done("Эта страница устарела.", markup=menu)
            text, markup = catalog_ops.booking_page(rows, int(raw_page), mine=op == "mine", tz=tz, ref=ref)
    except ValueError as exc:
        return done(f"📅 Не получилось: {bk.booking_error(exc)}")
    due = [d for d in bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts)) if d[0].customer_id == customer_id]
    if due and change is None:
        slot, minutes, label = due[0]
        text = f"⏰ Напоминание ({label}): {bk.fmt(slot, tz)}\n\n" + text
        change = {"step": "reminder_sent", "slot_id": slot.slot_id, "customer_id": slot.customer_id, "minutes": minutes, "revision": slot.revision}
    return done(text, change, markup)


def _participant_send(body, effects, env, text, customer_id, *, event_type=None, event_payload=None, notice=None):
    route = bk.booking_native_route(customer_id)
    if route and not (projection.bookings_business_scope_required() and body.get("business_id")):
        return {"ok": False, "reason": "booking_native_scope_required"}
    if not route and customer_id.startswith(("vk:", "max:", "cp:")):
        return {"ok": False, "reason": "booking_recipient_unverified"}
    body = {**body, "callback_query_id": None, "channel_policy": None, "_booking_notice": notice,
        **({"channel": route[0], "provider_account_id": route[1], "_booking_native": True} if route else {})}
    return send_tracked(body, effects, env, text=text, event_type=event_type, event_payload=event_payload, to_user_id=route[2] if route else customer_id)


def handle_partners(payload, effects, env, *, event_store):
    """Owner partner search: add candidates, rank against goal terms (advisory, never contacts anyone)."""
    from html import escape


    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "rank"), str(body.get("arg") or "").strip()
    active = active_businesses(event_store, tenant_id=tenant_id)
    scope = None
    if active:
        if op in {"join", "message_in", "stop"}:
            scope = catalog_ops.partner_contact_scope(body, event_store, active, op, arg)
        else:
            scope = _owner_view_scope(body, event_store, tenant_id, "business_manage")
        if not scope:
            return send_tracked(body, effects, env, text="Партнёрский раздел недоступен для этого бизнеса.", event_type=None, event_payload=None, ok=False)
        body["business_id"] = scope
    facts = flow_payloads(event_store, tenant_id=tenant_id, event_type="partners@v1", business_id=scope)
    known = pt.replay(facts)
    try:
        if op == "add":
            change = pt.parse_partner(arg)
            text = f"🤝 Партнёр добавлен: {change['name']} (всего {len(known | {change['partner_id']: None})})"
            return send_tracked(body, effects, env, text=text, event_type="partners@v1", event_payload=change)
    except ValueError as exc:
        return send_tracked(body, effects, env, text=f"🤝 Не получилось: {exc}", event_type=None, event_payload=None)
    if op in {"invite", "join", "message_in", "stop", "send", "inbox"}:
        import secrets
        import time

        from application.business_flows import partners as dialogue

        user_id = required_str(body, "user_id")
        channel = str(body.get("channel") or "telegram").strip()
        reply = partial(_flow_send, "partners@v1", body, effects, env)
        try:
            if channel != "telegram":
                raise ValueError("partner_dialogue_telegram_only")
            chat_id = str(body.get("source_chat_id") or "")
            if op in {"join", "message_in", "stop"} and chat_id != user_id:
                raise ValueError("partner_private_chat_required")
            if op == "invite":
                if arg not in known:
                    raise ValueError("partner_not_found")
                token = secrets.token_urlsafe(32)
                fact = dialogue.invitation(arg, token, int(time.time()) + 604800)
                return reply("🔐 Приглашение для партнёра " + escape(known[arg].name) +
                             "\nПередайте адресату лично: /partner_join " + token +
                             "\nТокен одноразовый, действует 7 дней.", fact)
            if op == "join":
                fact = dialogue.claim_invitation(facts, arg, user_id, now=int(time.time()))
                return reply("✅ Контакт подтверждён. Напишите: /partner_message Ваш текст. Отключить: /partner_stop" if fact
                             else "✅ Контакт уже подтверждён.", fact)
            if op == "stop":
                fact = dialogue.unsubscribe(facts, user_id)
                return reply("🚫 Переписка отключена. Новые сообщения вам не отправляются." if fact
                             else "ℹ️ Активная переписка не найдена.", fact)
            if op == "message_in":
                source_key = str(body.get("source_message_key") or
                                 env.decision.correlation_id or env.decision.decision_id)
                fact = dialogue.inbound_message(facts, user_id, arg, "telegram:" + user_id + ":" + source_key)
                return reply("✅ Сообщение принято. Владелец увидит его в разделе партнёров." if fact
                             else "✅ Сообщение уже учтено.", fact)
            if op == "inbox":
                if arg and arg not in known:
                    raise ValueError("partner_not_found")
                contacts = dialogue.bound_contacts(facts)
                messages = [f for f in facts if f.get("step") in {"partner_message_in", "partner_message_out"}
                            and (not arg or f.get("partner_id") == arg)]
                lines = [f"{'📩' if m['step'].endswith('in') else '📤'} "
                         f"{escape(known[m['partner_id']].name if m['partner_id'] in known else m['partner_id'])}: "
                         f"{escape(m['text'][:350])}" for m in messages[-10:]]
                return reply("🤝 Переписка (последние 10):\n" +
                             ("\n".join(lines) or "Пока пусто.")[:3300] +
                             f"\nПодключено контактов: {len(contacts)}\nОтвет: /partner_send ID | текст")
            ref, separator, content = arg.partition("|")
            partner_id = ref.strip()
            if not separator:
                raise ValueError("format: /partner_send ID | текст")
            key = str(env.decision.correlation_id or env.decision.decision_id)
            fact = dialogue.outbound_message(facts, partner_id, content, key)
            if any(f.get("step") == "partner_message_out" and f.get("message_key") == key for f in facts):
                return reply("ℹ️ Ответ уже отправлялся, повторная отправка заблокирована.")
            recipient = dialogue.bound_contacts(facts)[partner_id]
            # Only the existing canonical messaging effect may perform transport I/O.
            # Recording the fact is coupled to the verified delivery receipt.
            return send_tracked({**body, "channel": "telegram"}, effects, env,
                                text=escape(fact["text"]), event_type="partners@v1",
                                event_payload=fact, to_user_id=recipient)
        except (ValueError, LookupError, PermissionError) as exc:
            return reply(f"🤝 Не получилось: {exc}")
    partner_markup = {"inline_keyboard": [
        [{"text": "🤝 Список партнёров", "callback_data": "cp:partner:rank"}],
        [{"text": "🧾 Коммерческие предложения", "callback_data": "cp:partner:quotes"}],
        [{"text": "📩 Переписка", "callback_data": "cp:partner:inbox"}],
        [{"text": "⬅️ Главное меню", "callback_data": "menu_main"}],
    ]}
    if op == "ai_draft":
        scope = _sales_ai_scope(body, event_store, tenant_id)
        settings = sa.scoped_settings(flow_payloads(event_store, tenant_id=tenant_id,
            event_type="business_admin@v1"), scope) if scope is not None else {}
        return catalog_ops.partner_ai_draft(arg, known, settings, body, effects, env,
            send=lambda text: send_tracked(body, effects, env, text=text,
                event_type=None, event_payload=None, reply_markup=partner_markup))
    if op in {"quote", "quotes", "approve_quote", "reject_quote"}:
        return catalog_ops.partner_quote_flow(
            op, arg, facts, known, partner_markup, tenant_id=tenant_id,
            event_store=event_store, user_id=required_str(body, "user_id"), business_id=scope,
            done=lambda text, change, markup: send_tracked(
                body, effects, env, text=text, event_type="partners@v1" if change else None,
                event_payload=change, reply_markup=markup,
            ),
        )
    if op in {"campaign", "ref_result"}:
        if scope and op == "ref_result":
            return send_tracked(body, effects, env, text="Результат считается только по фактически подтверждённой записи.", event_type=None, event_payload=None, ok=False)
        text, ch = catalog_ops._partner_growth(pt, op, arg, tenant_id, known, facts)
        return send_tracked(body, effects, env, text=text, event_type="partners@v1" if ch else None, event_payload=ch)
    if op in {"status", "pitch", "ref"}:
        text, change = pt.partner_card(known, op, arg, tenant_id, facts, scope or "",
            flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1", business_id=scope) if scope and op == "ref" else ())
        if scope and op == "ref":
            text = catalog_ops.partner_referral_link(text)
        return send_tracked(body, effects, env, text=text,
                            event_type="partners@v1" if change else None, event_payload=change)
    terms = [t for t in arg.replace(",", " ").split() if t]
    fits = pt.rank(known, terms)
    lines = [
        f"{i}. {f.partner.name} [{f.partner.partner_id}] — {f.total:.0f}/100" + (f" ({'; '.join(f.reasons)})" if f.reasons else "")
        for i, f in enumerate(fits, 1)
    ]
    head = f"🤝 Партнёры под цель «{' '.join(terms) or 'любая'}» (рекомендации, ничего не отправляется):"
    return send_tracked(
        body,
        effects,
        env,
        text=head + "\n\n" + ("\n".join(lines) or "Список пуст: /partner_add") +
        "\n\n📩 Переписка: /partner_inbox · Пригласить: /partner_invite ID · Ответ: /partner_send ID | текст" +
        "\n🧾 Цены: /partner_quotes · черновик: /partner_quote ID | копейки | RUB | условия",
        event_type=None,
        event_payload=None,
        reply_markup=partner_markup,
    )


def handle_offer_ladder(payload, effects, env, *, event_store):
    """Owner offer ladder: add steps, show next eligible offers for an evidence score (no auto-selling)."""

    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "show"), str(body.get("arg") or "").strip()
    scope = _owner_view_scope(body, event_store, tenant_id, "business_manage") if active_businesses(event_store, tenant_id=tenant_id) else None
    if not scope and active_businesses(event_store, tenant_id=tenant_id):
        return send_tracked(body, effects, env, text="Раздел недоступен для этого бизнеса.", event_type=None, event_payload=None, ok=False)
    if scope:
        body["business_id"] = scope
    steps, _ = ld.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1", business_id=scope))
    try:
        if op == "add":
            change = ld.parse_step(arg, position=len(steps) + 1)
            text = f"🪜 Ступень {change['position']}: {ld.KINDS[change['kind']]} — {change['title']} (порог {change['min_score']:.2f})"
            return send_tracked(body, effects, env, text=text, event_type="offer_ladder@v1", event_payload=change)
        score = float(arg.replace(",", ".")) if arg else 1.0
        eligible = ld.candidates(steps, evidence_score=score)
    except ValueError as exc:
        return send_tracked(body, effects, env, text=f"🪜 Не получилось: {exc}", event_type=None, event_payload=None)
    lines = [ f"{s.position}. {ld.KINDS[s.kind]} — {s.title}" + (" · нужно ваше подтверждение" if s.requires_approval else "")
        for s in eligible
    ]
    text = f"🪜 Доступные предложения при оценке {max(0.0, min(score, 1.0)):.2f}:\n\n" + ( "\n".join(lines) or "Нет доступных ступеней." )
    return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None)


def _viewer_id(body) -> int:
    raw = str(body.get("user_id") or "")
    return int(raw) if raw.isdigit() and len(raw) <= 19 else 0


def _record_owner_fact(body, effects, env, event_type, change, readback):
    fact = {**change, "tenant_id": required_str(body, "tenant_id"), "business_id": str(body.get("business_id") or "")}
    result = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                                 user_id=required_str(body, "user_id"), event_type=event_type, payload=fact)
    return bool((result or {}).get("ok") and any(all(p.get(k) == v for k, v in fact.items()) for p in readback()))


def _cockpit(body, effects, env, future, steps, facts, now, team=None, timed=None, *, tz):
    """Owner cockpit screens (cpm:*) over the same projections; buttons re-enter this action."""
    # Keep this single import statement: each module is used only by the cockpit
    # projection, which has one canonical owner. Do not introduce ten imports.
    # isort: off
    from application.business_flows import (
        admin as ad, bookings as bk, catalog as ct, cockpit as cp,
        cockpit_booking as cb, cockpit_events as ce, cockpit_money as cm,
        cockpit_sales as cs, event_series as es, partners as pt, sales as sl,
    )
    # isort: on

    snap = cp.Snapshot( slots=future, partners=list(pt.replay(facts("partners@v1")).values()), steps=steps,
        bots=list(botprov.replay(facts("bot_provisioning@v1")).values()),
        fmt_slot=partial(bk.fmt, tz=tz),
        admin=ad.replay(facts("business_admin@v1")),
        series=es.replay(facts("event_series@v1")),
        all_slots=sorted(bk.replay(facts("bookings@v1")).values(), key=lambda x: x.starts_at_ms),
        now_ms=now,
        money_text=ad.render_summary,
        sales=sl.replay(facts("sales_pipeline@v1")),
        sales_rows=timed("sales_pipeline@v1") if timed else [], booking_rows=timed("bookings@v1") if timed else [],
        external_product_facts=facts("business_admin@v1"),
        business_id=str(body.get("business_id") or ""),
        team=team or {},
        catalog=ct.replay(facts("business_admin@v1")),
        timezone_name=tz,
        viewer_id=_viewer_id(body),
        connections=nc.messenger_connections(facts("business_admin@v1")),
    )
    parsed = cp.parse(str(body.get("arg") or "cpm:menu"))
    change = None
    event_type = None
    after, screen, prefix = snap, parsed, ""
    try:
        if parsed.action == "sales-ev":
            change = cs.mutation(parsed.args, snap.sales, sales_facts=facts("sales_pipeline@v1"), consent_facts=facts("business_admin@v1"), scope=str(body.get("business_id") or ""))
            after = replace(snap, sales=sl.replay([*facts("sales_pipeline@v1"), change]))
            screen = cp.Parsed("sales-lead", (change["lead_id"],))
            prefix = cs.result_text(change, after.sales) + "\n\n"
            event_type = "sales_pipeline@v1"
        elif parsed.action in ce.MUTATIONS:
            note, change = ce.mutation(parsed.action, parsed.args, snap)
            after = replace(snap, series=es.replay([*facts("event_series@v1"), *([change] if change else [])]))
            screen, prefix = cp.Parsed("ev-conduct"), note + "\n\n"
            event_type = "event_series@v1" if change else None
        elif parsed.action in cm.MUTATIONS:
            note, change = cm.mutation(parsed.action, parsed.args, snap)
            after = replace(snap, admin=ad.replay([*facts("business_admin@v1"), *([change] if change else [])]))
            screen, prefix = cp.Parsed("payments", ("0",)), note + "\n\n"
            event_type = "business_admin@v1" if change else None
        elif parsed.action in cb.MUTATIONS:
            change = cb.mutation(parsed.args, snap.admin, now_ms=now, tz=tz)
            if change["slot_id"] in bk.replay(facts("bookings@v1")):
                return send_tracked( body, effects, env, text="Это время уже добавлено.", event_type=None, event_payload=None )
            screen = cp.Parsed("bookings", ("0",))
            event_type = "bookings@v1"
    except ValueError as exc:
        return send_tracked( body, effects, env, text=f"⚠️ Не получилось: {exc}", event_type=None, event_payload=None )
    text, rows = cp.render(screen, after, is_owner=True)
    if parsed.action in cb.MUTATIONS:
        text = cb.result_text(change, tz) + "\n\nДобавить ещё: кнопка ниже."
    if event_type == "business_admin@v1" and change:
        if not _record_owner_fact(body, effects, env, event_type, change, lambda: facts(event_type)):
            return send_tracked(body, effects, env, text="Запись не подтверждена. Проверьте историю и повторите.", event_type=None, event_payload=None, ok=False, reason="business_change_not_recorded")
        event_type, change = None, None
    return send_tracked(body, effects, env, text=prefix + text, event_type=event_type, event_payload=change, reply_markup=cp.markup(rows))

def _actor_permits(body: dict, *, event_store, tenant_id: str, permission: str) -> bool:
    """Re-check a signed request against durable roles; ignore client UX roles."""
    from core.users.roles import permissions_for

    actor, requested = str(body.get("user_id") or "").strip(), str(body.get("business_id") or "").strip()
    if not actor or not tenant_id or (requested and current_execution_business_id() not in ("", None, requested)):
        return False
    try:
        roles = rr.roles_for_user(event_store, tenant_id=tenant_id, user_id=actor, business_id=str(current_execution_business_id() or requested))
        return permission in permissions_for(is_platform_admin=rr.platform_admin(actor), roles=roles)
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return False


def _owner_view_scope(body, event_store, tenant_id, permission):
    """Use exact durable scope even with legacy role aggregation enabled."""
    from core.users.roles import permissions_for

    actor = required_str(body, "user_id")
    bound, requested = current_execution_business_id(), str(body.get("business_id") or "").strip()
    grants, active = rr.role_bindings(event_store, tenant_id=tenant_id, user_id=actor), active_businesses(event_store, tenant_id=tenant_id)
    def allowed(business):
        return permission in permissions_for(is_platform_admin=rr.platform_admin(actor), roles=grants.get("", set()) | grants.get(business, set()))
    if bound and requested and bound != requested:
        return None
    scope = bound or requested
    if not scope and active:
        candidates = [b for b in active if allowed(b)]
        scope = candidates[0] if len(candidates) == 1 else ""
        if not scope:
            return None
    return scope if (not active or scope in active) and allowed(scope) else None


def handle_business_ops_summary(payload, effects, env, *, event_store, now_ms: int | None = None):
    """Owner operations summary over the business-flow projections (read-only)."""

    body = require_mapping(payload or {})
    tenant_id, now = required_str(body, "tenant_id"), now_ms or _now_ms()
    if str(body.get("op") or "") == "admin_analytics":
        from contracts.action_budget import ADMIN_ANALYTICS_ROUTES

        route = str(body.get("arg") or "").strip()
        authorized = _actor_permits(
            body, event_store=event_store, tenant_id=tenant_id,
            permission="administration",
        )
        if not authorized or route not in ADMIN_ANALYTICS_ROUTES:
            return send_tracked(
                body, effects, env, text="Доступ к аналитике запрещён.",
                event_type=None, event_payload=None, ok=False, reason="forbidden",
            )
        text = render_admin_analytics(event_store=event_store, tenant_id=tenant_id, route=route, now_ms=now,
                                      business_id=str(body.get("business_id") or ""))
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None)

    if str(body.get("arg") or "").startswith("cpm:sales-ev:ai_") and _sales_ai_scope(body, event_store, tenant_id) is None:
        return send_tracked(body, effects, env, text="Черновик ИИ устарел или недоступен.", event_type=None, event_payload=None)
    from core.users.roles import cockpit_permission
    op = str(body.get("op") or "")
    permission = cockpit_permission(str(body.get("arg") or "cpm:menu")) if op == "cockpit" else {"outcomes": "payments", "trace": "customers", "economics": "analytics", "journey": "analytics"}.get(op, "business_read")
    selected = _owner_view_scope(body, event_store, tenant_id, permission)
    if selected is None:
        return send_tracked(body, effects, env, text="Выберите доступный бизнес. Доступ к данным запрещён.", event_type=None, event_payload=None, ok=False, reason="forbidden")
    body["business_id"] = selected
    def timed(event_type):
        return [(at, p) for at, p in flow_rows(event_store, tenant_id=tenant_id, event_type=event_type, business_id=selected or None)
                if str(p.get("business_id") or "") == selected]
    def facts(event_type: str) -> list[dict]:
        return [p for _, p in timed(event_type)]

    slots = bk.replay(facts("bookings@v1"))
    future = bk.upcoming(slots, now_ms=now)
    booked = [s for s in future if s.status == "booked"]
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))  # P5-3
    steps, _ = ld.replay(facts("offer_ladder@v1"))
    if op == "cockpit":
        if selected:
            staff = rr.team_cards(event_store, tenant_id=tenant_id, business_id=selected)["staff"]
            team = {"roles": {x["user_id"]: x["roles"] for x in staff}, "perms": {x["user_id"]: x["extra_permissions"] for x in staff}}
        else:
            team = {"roles": rr.team_roles_snapshot(event_store, tenant_id=tenant_id), "perms": rr.team_perms_snapshot(event_store, tenant_id=tenant_id)}
        return _cockpit(body, effects, env, future, steps, facts, now, team, timed=timed, tz=tz)
    if op in ("outcomes", "trace", "economics", "journey"):
        text = catalog_ops._revenue_text(op, str(body.get("arg") or "").strip(), now, timed)
        if selected:
            text += "\nТолько записи выбранного бизнеса; старые записи без привязки не учитываются."
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None)
    deletions = len(facts("privacy_deleted@v1"))
    bots = {p.get("username") for p in facts("bot_provisioning@v1") if p.get("username")}
    text = ( "📊 Операционная сводка\n\n" f"Слоты впереди: {len(future)} (занято {len(booked)}, свободно {len(future) - len(booked)})\n"
        + (f"Ближайшая встреча: {bk.fmt(booked[0], tz)}\n" if booked else "")
        + f"Партнёров в базе: {len(pt.replay(facts('partners@v1')))}\n"
        f"Ступеней лестницы предложений: {len(steps)}\n"
        f"Подключаемых ботов: {len(bots)}\n"
        f"Удалений ПДн по запросу: {deletions}"
    )
    return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None)


def _bind_publication_business(body, event_store, tenant_id):
    bound, requested = current_execution_business_id(), str(body.get("business_id") or "").strip()
    scope = bound or requested
    if (bound and requested and bound != requested
            or not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage")
            or scope and scope not in member_businesses(event_store, tenant_id=tenant_id, actor=required_str(body, "user_id"))):
        return False
    body["business_id"] = scope
    return True


def _sales_ai_scope(body, event_store, tenant_id):
    """Reuse the signed business and current role authority; empty is legacy only."""
    active = active_businesses(event_store, tenant_id=tenant_id)
    allowed = member_businesses(event_store, tenant_id=tenant_id, actor=required_str(body, "user_id")) if active else {}
    requested = str(body.get("business_id") or current_execution_business_id() or "").strip()
    if active and not requested and len(allowed) == 1:
        requested = next(iter(allowed))
    body["business_id"] = requested
    if not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage"):
        return None
    return requested if (requested in allowed if active else not requested) else None

def handle_business_admin(payload, effects, env, *, event_store, settings_gateway=None, organization_idempotency_path=None, now_ms: int | None = None, vault=None):
    """Owner admin ops (settings, autopilot, prices, recorded payments/refunds, approvals)."""

    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "summary"), str(body.get("arg") or "").strip()
    if op == "account_review":
        text, ok = admin_ops.native_account_review(event_store, tenant_id=tenant_id, actor_id=required_str(body, "user_id"), arg=arg,
                                               bound_business_id=current_execution_business_id())
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None, ok=ok, reason="" if ok else "account_review_unavailable")
    admin_facts = flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
    st = ad.replay(admin_facts)

    done = partial(_flow_send, "business_admin@v1", body, effects, env)
    if op in {"pay", "refund", "price", "customer_archive", "audit"}:
        scope = _owner_view_scope(body, event_store, tenant_id, {"customer_archive": "customers", "audit": "business_manage"}.get(op, "payments"))
        if scope is None:
            return send_tracked(body, effects, env, text="Доступ запрещён.", event_type=None, event_payload=None, ok=False, reason="forbidden")
        body["business_id"] = scope
        admin_facts = [p for p in admin_facts if str(p.get("business_id") or "") == scope]
        st = ad.replay(admin_facts)
        def done(text, change=None, markup=None):
            if change and not _record_owner_fact(body, effects, env, "business_admin@v1", change,
                    lambda: [p for p in flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1") if str(p.get("business_id") or "") == scope]):
                return send_tracked(body, effects, env, text="Запись не подтверждена. Проверьте историю и повторите.", event_type=None, event_payload=None, ok=False, reason="business_change_not_recorded")
            return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None, reply_markup=markup)

    if op.startswith(("ad_", "post")) or op in {*ad.APPROVAL_NEXT, "approvals"}:
        if not _bind_publication_business(body, event_store, tenant_id):
            reason = "publication_business_access_denied" if op.startswith("post") else "advertising_business_access_denied"
            return {"ok": False, "status": "rejected", "reason": reason}
        scope = body["business_id"]
        ad_scopes = {p["approval_id"]: str(p.get("business_id") or "") for p in admin_facts
                     if p.get("step") == "approval_requested" and p.get("draft_id")}
        st = replace(st, approvals={k: v for k, v in st.approvals.items() if ad_scopes.get(k, scope) == scope})

    if op in {"organization_show", "organization_create", "organization_name", "organization_type"}:
        text, markup = catalog_ops._organization_settings( event_store=event_store, idempotency_path=organization_idempotency_path,
            body=body, tenant_id=tenant_id, op=op, arg=arg, decision_id=env.decision.decision_id)
    elif op in {"notifications_show", "notifications_toggle", "notifications_level"}:
        if not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage"):
            return send_tracked(body, effects, env, text="Доступ запрещён.", event_type=None, event_payload=None, ok=False, reason="forbidden")
        try:
            text, markup = catalog_ops.notification_preferences(settings_gateway=settings_gateway, tenant_id=tenant_id,
                                                     user_id=required_str(body, "user_id"), operation=op)
        except (RuntimeError, ValueError):
            text, markup = "🔔 Настройки не сохранены. Попробуйте ещё раз.", None
    elif op == "programs":
        scope = _owner_view_scope(body, event_store, tenant_id, "business_manage")
        if not scope or scope not in active_businesses(event_store, tenant_id=tenant_id):
            return send_tracked(body, effects, env, text="Выберите доступный бизнес через /sales_business.", event_type=None, event_payload=None, ok=False, reason="forbidden")
        body["business_id"] = scope
        text, markup = catalog_ops.program_screen(body, arg, event_store=event_store, actor=required_str(body, "user_id"), scope=scope,
            decision_id=env.decision.decision_id)
    else:
        text = None
    if text is not None:
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None, reply_markup=markup)
    if op == "program_lesson_complete":
        return catalog_ops._program_lesson_complete(body, env, event_store=event_store, idempotency_path=organization_idempotency_path, arg=arg)
    if op in catalog_ops.XP_OPS:
        scope = current_execution_business_id()
        if (op.startswith("xp_uiii_") and not scope) or scope and (scope not in member_businesses(event_store, tenant_id=tenant_id, actor=required_str(body, "user_id"))
                      or not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage")):
            return {"ok": False, "status": "rejected", "reason": "xp_business_access_denied"}
        from crm.customer_registry import CustomerRegistry

        def xp_done(text, change=None, markup=None):
            if (scope and change and (change.get("step") == "xp_bound" or change.get("step") == "xp_uiii_rights" and change.get("allowed") or change.get("observation"))
                    and not CustomerRegistry.is_active_customer(event_store, tenant_id=tenant_id, business_id=scope,
                                                           customer_id=str(change.get("customer_id") or ""))):
                return {"ok": False, "status": "rejected", "reason": "xp_customer_inactive"}
            return send_tracked(body, effects, env, text=text, event_type="business_admin@v1" if change else None, event_payload=change, reply_markup=markup)

        try:
            return admin_ops._external_products(xp_done, op, arg, admin_facts, tenant_id=tenant_id, body=body, now_ms=now_ms or _now_ms(), vault=vault)
        except ValueError as exc:
            return done(f"🔌 Не получилось: {exc}")
    try:
        if op == "setting":
            key = arg.partition("=")[0].strip().casefold()
            if key.startswith(pt.PARTNER_BUDGET_KEY_PREFIX) and active_businesses(event_store, tenant_id=tenant_id):
                scope = _owner_view_scope(body, event_store, tenant_id, "business_manage")
                if not scope:
                    return done("Выберите доступный бизнес через /sales_business.")
                ch = ad.set_setting(st, arg)
                return done(f"⚙️ {ch['key']} = {ch['value']}", {**ch, "business_id": scope})
            if key in sa.SALES_AI_SETTINGS or "=" not in arg:
                scope = _sales_ai_scope(body, event_store, tenant_id)
                settings = sa.scoped_settings(admin_facts, scope) if scope is not None else {}
                if key in sa.SALES_AI_SETTINGS and "=" in arg:
                    if scope is None:
                        return done("Выберите доступный бизнес через /sales_business.")
                    ch = ad.set_setting(st, arg)
                    ch["value"] = sa.normalize_setting(ch["key"], ch["value"])
                    return done(f"⚙️ {ch['key']} = {ch['value']}", {**ch, **({"business_id": scope} if scope else {})})
            if projection.bookings_business_scope_required() and ("=" not in arg or arg.partition("=")[0].strip().casefold() == "offer_url"):
                if gate := _booking_gate(body, effects, env, event_store, op):
                    return gate
                scope = body["business_id"]
                st = ad.replay([p for p in admin_facts if p.get("key") != "offer_url" or p.get("business_id") == scope])
            if "=" not in arg:
                visible = {**{k: v for k, v in st.settings.items() if k not in sa.SALES_AI_SETTINGS}, **settings}
                if active_businesses(event_store, tenant_id=tenant_id):
                    budget_scope = _owner_view_scope(body, event_store, tenant_id, "business_manage")
                    visible = {k: v for k, v in visible.items() if not k.startswith(pt.PARTNER_BUDGET_KEY_PREFIX)}
                    if budget_scope:
                        visible.update({k: v for k, v in ad.replay([p for p in admin_facts if p.get("business_id") == budget_scope]).settings.items() if k.startswith(pt.PARTNER_BUDGET_KEY_PREFIX)})
                return done("\n".join(f"{k} = {v}" for k, v in sorted(visible.items())) or "⚙️ Настроек пока нет.")
            ch = ad.set_setting(st, arg)
            if ch["key"] == "offer_url" and body.get("business_id"):
                ch["business_id"] = body["business_id"]
            return done(f"⚙️ {ch['key']} = {ch['value']}", ch)
        if op == "customer_archive":
            slots = bk.replay([p for p in flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1", business_id=scope or None) if str(p.get("business_id") or "") == scope])
            known = {x.customer_id for x in slots.values() if x.customer_id}
            ch = ad.archive_customer(st, arg, known)
            cid = arg.split()[0]
            if ch is None:
                return done(f"👤 Клиент {cid[-6:]}: без изменений.")
            hidden = ch["step"] == "customer_archived"
            return done( f"👤 Клиент {cid[-6:]} " + ( "скрыт из списка (история сохранена). Вернуть: /customer_archive ID off" if hidden
                    else "возвращён в список."
                ),
                ch,
            )
        if op == "autopilot":
            ch = ad.set_autopilot(st, arg)
            on = ch["value"] == "1" if ch else st.autopilot
            return done(f"🤖 Автопилот {'включён' if on else 'выключен'}" + ("" if ch else " (без изменений)"), ch)
        if op == "price":
            if not arg:
                rows = [f"• {o} — {ad.money(a, c)}" for o, (a, c) in sorted(st.prices.items())]
                return done("🏷 Цены\n" + ("\n".join(rows) or "Цен пока нет."))
            ch = ad.set_price(st, arg)
            return done(f"🏷 {ch['offering']}: {ad.money(ch['amount_minor'], ch['currency'])}", ch)
        if op == "pay":
            ch, prior = ad.record_payment(st, arg)
            if ch is None:
                return done(f"💳 Платёж {prior.reference} уже записан ({ad.money(prior.amount_minor, prior.currency)})")
            text = f"💳 Платёж {ch['reference']}: {ad.money(ch['amount_minor'], ch['currency'])} — {ch['offering']}"
            return done(text, ch)
        if op == "refund":
            ch = ad.refund_payment(st, arg)
            return done( f"↩️ Возврат {ad.money(ch['amount_minor'], st.payments[ch['payment_id']].currency)} записан" if ch
                else "↩️ Этот возврат уже записан",
                ch,
            )
        if op in ad.APPROVAL_NEXT:
            ch = ad.decide_approval(st, op, arg)
            if scope and arg.isdigit() and ch["approval_id"] in ad_scopes:
                return done("Укажите код согласования из /approvals, не порядковый номер.")
            return done(f"✅ Решение записано: {ch['status']}", ch)
        if op in {"invites", "invite_new", "join"}:
            from application.business_flows import invites as iv

            invs, now = iv.replay(admin_facts), now_ms or _now_ms()
            if op == "invite_new":
                import secrets

                token = secrets.token_urlsafe(12)
                return done(iv.issued_text(token), iv.issue(token, now_ms=now))
            if op == "join":
                ch = iv.claim(invs, arg, customer_user_id=required_str(body, "user_id"), now_ms=now)
                return done("✅ Вы подключены к бизнесу. /slots — расписание, /me — кабинет", ch)
            customers = len({i.claimed_by for i in invs.values() if i.claimed_by})
            return done(iv.invites_text(invs, now_ms=now, customers=customers))
        if op.startswith("policy"):
            from application.business_flows import automation_policy as apol

            pols, now = apol.replay(admin_facts), now_ms or _now_ms()
            if op == "policy_draft":
                ch = apol.draft(pols, arg, now_ms=now)
                return done(f"📝 Черновик политики v{ch['version']}. Подтвердить: /policy_approve", ch)
            if op == "policy_approve":
                ch = apol.approve(pols, now_ms=now)
                return done(f"✅ Политика v{ch['version']} действует", ch)
            if op == "policy_revoke":
                ch = apol.revoke(pols, now_ms=now)
                return done(f"⛔ Политика v{ch['version']} отозвана — автоматизация остановлена", ch)
            if op == "policy_check":
                parts = [x.strip() for x in arg.split("|")]
                amount = ad.parse_money(parts[2])[0] if len(parts) > 2 and parts[2] else 0
                channel = parts[1] if len(parts) > 1 else ""
                tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))
                verdict, why = apol.check( pols, parts[0], channel=channel, amount_minor=amount, now_ms=now, timezone_name=tz )
                label = {"allow": "✅ Разрешено", "needs_approval": "🧾 Нужно подтверждение", "deny": "⛔ Запрещено"}[ verdict ]
                ch = None
                if verdict == "needs_approval":
                    eff = apol.effective(pols, now_ms=now)
                    ch = apol.approval_for(parts[0], channel, amount, version=eff.version, now_ms=now)
                    ch = None if ch["approval_id"] in st.approvals else ch
                return done(f"{label}: " + "; ".join(why) + ("\n/approvals" if verdict == "needs_approval" else ""), ch)
            return done(apol.render(pols, now_ms=now))
        if op in catalog_ops.CATALOG_OPS:
            return catalog_ops._catalog(done, op, arg, admin_facts, now_ms or _now_ms(), **admin_ops._tz_scope(body, event_store, organization_idempotency_path, env))
        if op in catalog_ops.COMMERCE_OPS:
            return catalog_ops._commerce(done, body, st, op, arg, tenant_id=tenant_id, event_store=event_store)
        if op.startswith("ad_"):
            return _ads(body, lambda text, change=None: done(text, {**change, "business_id": scope} if change and scope else change),
                        st, op, arg, admin_facts, lambda: sl.replay(flow_payloads(event_store, tenant_id=tenant_id,
                            business_id=scope or None, event_type="sales_pipeline@v1")), effects=effects, env=env)
        if op == "audit":
            return done( "🧾 Журнал действий владельца\n" + "\n".join(ad.audit_lines(admin_facts, limit=int(arg) if arg.isdigit() else 20)) )
        if op.startswith("post"):
            from application.business_flows import publications as pb

            if scope and not pb.can_manage(event_store, tenant_id=tenant_id, business_id=scope, actor=required_str(body, "user_id")):
                return {"ok": False, "status": "rejected", "reason": "publication_business_access_denied"}
            if scope and arg and op != "post_add" and not arg.startswith("pub_") and not (op == "posts" and arg.startswith("page:")):
                return done("Укажите код публикации из /posts, не порядковый номер.")
            try:
                text, change, markup = pb.handle(op, arg, admin_facts, business_id=scope, now_ms=now_ms or _now_ms(),
                                                 tz=business_timezone(event_store, tenant_id=tenant_id, business_id=scope))
                if change:
                    # Internal calendar mutations are facts, not claims about external delivery.
                    # Persist before the owner's reply, and verify the authoritative projection.
                    expected = pb.replay([p for p in [*admin_facts, change] if str(p.get("business_id") or "") == scope])
                    receipt = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                        user_id=required_str(body, "user_id"), event_type="business_admin@v1",
                        payload={**change, "tenant_id": tenant_id, "user_id": body["user_id"]})
                    actual = pb.replay([p for p in flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
                                        if str(p.get("business_id") or "") == scope])
                    if not (receipt or {}).get("ok") or actual.get(change["pub_id"]) != expected[change["pub_id"]]:
                        raise ValueError("Изменение не подтверждено. Обновите календарь.")
            except ValueError as exc:
                return done(f"⚠️ Не получилось: {exc}")
            return done(text, markup=markup)
        if op == "approvals":
            rows = [ad.format_approval(a.approval_id if scope and a.approval_id in ad_scopes else i, a)
                    for i, a in enumerate(st.approvals.values(), 1)]
            return done("🧾 Действия автоматизации на подтверждение\n" + ("\n".join(rows) or "Нет запросов."))
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    return done(ad.render_summary(st))


def handle_event_series(payload, effects, env, *, event_store, now_ms: int | None = None):
    """Warm-ups before booked events and opt-in sales follow-ups after them (event_series@v1)."""
    from application.business_flows import event_series as es
    from application.business_flows import event_wizard as wz
    from application.business_flows.cockpit import markup as _markup

    body = require_mapping(payload or {})
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    op, arg, now = str(body.get("op") or "preview"), str(body.get("arg") or "").strip(), now_ms or _now_ms()

    if op == "adproject" and not _bind_publication_business(body, event_store, tenant_id):
        return {"ok": False, "status": "rejected", "reason": "advertising_business_access_denied"}

    def facts(event_type: str) -> list[dict]:
        return flow_payloads(event_store, tenant_id=tenant_id, event_type=event_type, business_id=scope)

    def done(text, change=None, rows=None):
        def record():
            return effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                user_id=user_id, event_type="event_series@v1", payload={**change, "tenant_id": tenant_id, "user_id": user_id,
                "business_id": str(body.get("business_id") or "")})
        recorded = False
        # Registration, withdrawal and campaign stops are durable before acknowledgement.
        if change and op in {"pub_register", "pub_revoke", "pub_cancel_yes", "pub_leave_yes", "pub_limits"}:
            saved = bool((record() or {}).get("ok"))
            if saved and op == "pub_register":
                from application.business_flows import public_events as pe
                reg = pe.replay(facts("event_series@v1")).registrations.get(change["registration_id"])
                fields = ("registered_by", "event_id", "email_hash") if change["step"] == "pub_registration" else ("customer_id",)
                saved = bool(reg and reg.status == "registered" and all(getattr(reg, key) == change[key] for key in fields))
            if not saved:
                if op == "pub_register":
                    message = "Привязка клиента не сохранена; повторите регистрацию с тем же email." if change.get("step") == "pub_registration_customer" else "Регистрация не сохранена; повторите запрос."
                    return send_tracked(body, effects, env, text=message, event_type=None, event_payload=None, ok=False, reason="event_change_not_recorded")
                return {"ok": False, "reason": "event_change_not_recorded"}
            recorded, change = True, None
        result = send_tracked(body, effects, env, text=text, event_type="event_series@v1" if change else None,
                              event_payload=change, reply_markup=_markup(rows) if rows else None)
        if recorded:
            result["event_recorded"] = True
        if change and op in public_event_ops.PUB_OPS and body.get("channel") in {"vk", "max"}:
            delivery = result.get("delivery") or {}
            meta = delivery.get("meta") or {}
            if not delivery.get("ok") and meta.get("mode") == "approval_required" and meta.get("approval_id") and meta.get("approval_required"):
                result["event_recorded"] = bool((record() or {}).get("ok"))
        return result

    scope = None
    try:
        if op in public_event_ops.PUB_OPS:
            return public_event_ops.public_event_op(op, arg, body=body, effects=effects, env=env, facts=facts,
                                                    done=done, now_ms=now, event_store=event_store)
        if op in public_event_ops.MEDIA_OPS:
            return public_event_ops.media_op(op, arg, body=body, effects=effects, env=env, facts=facts, done=done, now_ms=now, event_store=event_store)
        # Legacy booking IDs are Telegram peers. Never reuse them in the operator's native channel.
        if op in {"dispatch", "offers_on", "offers_off"} and delivery_kwargs(body)["channel"] != "telegram":
            return done("Серии по записи доступны в Telegram. Для предложений вебинара в этом канале используйте /event_offers и код события.")
        if gate := _booking_gate(body, effects, env, event_store, op):
            return gate
        scope = body["business_id"] if projection.bookings_business_scope_required() else None
        series = facts("event_series@v1")
        st, slots = es.replay(series), bk.replay(facts("bookings@v1"))
        tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))
        if op == "landing":
            return public_event_ops._landing(body, effects, env, facts, slots, arg, done, tz=tz)
        if op == "visual_publish":
            return catalog_ops._visual_publish(body, facts, arg, done)
        if op == "visual":
            return catalog_ops._visual(body, effects, env, facts, arg, done, now_ms=now, event_store=event_store)
        if op in ("offers_on", "offers_off"):
            on = op == "offers_on"
            msg = ( "🔔 Буду присылать предложения после встреч." if on else "🔕 Предложения больше не придут. Вернуть: /offers_on" )
            return done(msg, es.consent(user_id, on))
        if op == "warmup_days":
            ch = es.parse_warmup_days(arg)
            return done("🔥 Прогрев: за " + ", ".join(str(d) for d in ch["days"]) + " дн. до встречи", ch)
        if op == "text":
            ch = es.set_text(arg)
            return done(f"✏️ Текст {ch['kind']} {ch['segment']} {ch['stage']} сохранён", ch)
        if op == "reset":
            ch = es.reset_text(arg)
            return done(f"↩️ Текст {ch['kind']} {ch['segment']} {ch['stage']} — снова шаблон", ch)
        if op == "attendance":
            past = sorted( (s for s in slots.values() if s.status == "booked" and s.starts_at_ms <= now), key=lambda s: -s.starts_at_ms, )
            if not arg:
                rows = [ f"{i}. {bk.fmt(s, tz)} — {st.attendance.get((s.slot_id, s.customer_id), 'не отмечено')}"
                    for i, s in enumerate(past[:10], 1)
                ]
                return done( "🧾 Прошедшие встречи (/attendance N attended|no_show)\n" + ("\n".join(rows) or "Пока нет.") )
            n, _, status = arg.partition(" ")
            slot = past[int(n) - 1] if n.isdigit() and 0 < int(n) <= len(past) else None
            return done("🧾 Отмечено: " + status.strip(), es.mark_attendance(slot, status.strip(), now_ms=now))
        if op == "wizard_start":
            ch = wz.draft(user_id, arg)
            text, rows, _ = wz.step(ch["title"], "", now_ms=now, tz=tz)
            return done(text, ch, rows)
        if op == "wizard":
            title = wz.draft_title(series, user_id)
            text, rows, result = wz.step(title, arg, now_ms=now, tz=tz)
            if result is None:
                return done(text, rows=rows)
            if result["warmup"]:
                done("🔥 Прогрев: за " + ", ".join(map(str, result["warmup"]["days"])) + " дн.", result["warmup"])
            done("🧭 Мастер завершён", {"step": "wizard_done", "user_id": user_id})
            done("📌 Формат: " + wz.MODES[result["mode"]["mode"]], result["mode"])
            sent = None
            for slot in result["slots"]:
                message = ("✅ Слот открыт: " + bk.fmt(bk.Slot(slot["slot_id"], slot["title"], slot["starts_at_ms"], slot["duration_min"]), tz)
                           + f", {slot['duration_min']} мин")
                sent = send_tracked( body, effects, env, text=message, event_type="bookings@v1", event_payload=slot, )
            hint = "ссылку на комнату (https://…)" if result["mode"]["mode"] == "on" else "адрес площадки"
            done(f"Дальше: /event_place {slot['title']} | {hint}")
            return sent
        if op == "followups":
            ch = es.followup_settings(st, arg) if arg else None
            return done(es.followup_status(es.replay([*series, ch]) if ch else st), ch)
        if op == "place":
            title, _, value = arg.partition("|")
            known = wz.places(facts("event_series@v1")).get(" ".join(title.split()).casefold()[:120], {})
            mode = known.get("mode") or ("on" if value.strip().startswith("https://") else "off")
            ch = wz.place_fact(title, value.strip(), mode=mode)
            return done(("💻 Комната: " if mode == "on" else "📍 Площадка: ") + ch["place"], ch)
        if op == "dispatch":
            offer = ad.replay(facts("business_admin@v1")).settings.get("offer_url", "")
            due = es.due_messages(st, slots, now_ms=now, offer_url=offer)
            sent = 0
            for m in due:
                receipt = {"step": "series_sent", "key": m["key"], "kind": m["kind"]}
                out = _participant_send(body, effects, env, m["text"], m["to"], event_type="event_series@v1", event_payload=receipt)
                sent += bool((out or {}).get("ok"))
            note = "" if offer else "\n(Продажные письма выключены: задайте /setting offer_url = https://…)"
            return done(f"📨 Серия: отправлено {sent} из {len(due)}." + note)
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    return done("🗂 Сообщения серии\n\n" + "\n".join(es.previews(st)))


def handle_sales_pipeline(payload, effects, env, *, event_store, now_ms: int | None = None, lead_idempotency_path=None):
    """Owner sales pipeline (sales_pipeline@v1): leads, stages, next actions, notes, handoff."""

    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg, now = str(body.get("op") or "list"), str(body.get("arg") or "").strip(), now_ms or _now_ms()
    from application.lead.registry import CRM_LEAD_OPS

    if op in CRM_LEAD_OPS:
        return admin_ops._crm_lead_work(body, effects, env, event_store=event_store, lead_idempotency_path=lead_idempotency_path, op=op, arg=arg,
                              send=send_tracked)
    business_id = str(body.get("business_id") or "").strip() or None
    from config.env_flags import env_bool

    if op == "legacy_attribute":
        from application.business_flows.projection import (
            LEGACY_ATTRIBUTED,
            legacy_attribution,
            legacy_quarantine,
            legacy_quarantine_enabled,
        )
        from application.business_flows.projection import flow_payloads as sales_payloads
        from core.admin.roles_read_model import tenant_owner

        if not legacy_quarantine_enabled() or not business_id:
            return send_tracked(body, effects, env, text="Миграция лидов отключена или бизнес не выбран.",
                                event_type=None, event_payload=None)
        if not tenant_owner(event_store, tenant_id=tenant_id, user_id=str(body.get("user_id") or "")):  # P5-6
            return send_tracked(body, effects, env, text="Миграцию лидов выполняет только владелец аккаунта.", event_type=None, event_payload=None)
        if business_id not in active_businesses(event_store, tenant_id=tenant_id):
            return send_tracked(body, effects, env, text="Недоступный бизнес.",
                                event_type=None, event_payload=None)
        lead = arg.removeprefix("claim:") if arg.startswith("claim:") else ""
        raw = sales_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1")
        attributions = legacy_attribution(raw)
        if lead in attributions:
            return send_tracked(body, effects, env,
                                text="Лид уже привязан к бизнесу; повторная миграция не выполняется.",
                                event_type=None, event_payload=None)
        candidates = {row["lead_id"] for row in legacy_quarantine(raw)}
        if not lead or lead not in candidates:
            return send_tracked(body, effects, env, text="Нет такого непривязанного лида.",
                                event_type=None, event_payload=None)
        # Existing signed decision/executor event is the migration authority.
        # Never rewrite or duplicate old events.
        fact = {"step": LEGACY_ATTRIBUTED, "lead_id": lead, "business_id": business_id,
                "actor_id": str(body.get("user_id") or "")}
        return send_tracked(body, effects, env, text="✅ Лид привязан к выбранному бизнесу.",
                            event_type="sales_pipeline@v1", event_payload=fact)

    if env_bool("BAI_SALES_BUSINESS_SCOPE_REQUIRED", False):
        choices = active_businesses(event_store, tenant_id=tenant_id) if op == "inbound" else member_businesses(event_store, tenant_id=tenant_id, actor=str(body.get("user_id") or ""))  # P5-5
        def pick(message: str):
            buttons = [[{"text": f"🏢 {name}"[:60], "callback_data": f"sales:biz:{bid}"}]
                       for bid, name in list(choices.items())[:20]]
            return send_tracked(body, effects, env, text=message if buttons else
                                "Нет доступных бизнесов. Создайте бизнес в веб-кабинете.",
                                event_type=None, event_payload=None,
                                reply_markup={"inline_keyboard": buttons} if buttons else None)
        if op == "business_pick":
            return pick("Выберите бизнес для продаж:")
        if op == "business_select":
            if arg not in choices:
                return pick("Этот бизнес недоступен. Выберите бизнес:")
            effects.set_user_setting(
                decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                tenant_id=tenant_id, user_id=required_str(body, "user_id"),
                key="sales:business", value={"business_id": arg})
            return send_tracked(body, effects, env, text=f"✅ Выбран бизнес «{choices[arg]}».",
                                event_type=None, event_payload=None)
        if not business_id and op != "inbound" and len(choices) == 1:
            business_id = next(iter(choices))
            body["business_id"] = business_id
        if business_id not in choices:
            return pick("Выберите бизнес для продаж:") if op != "inbound" else send_tracked(
                body, effects, env, text=str(body.get("reply") or "Спасибо, сообщение получено.")[:1000],
                event_type=None, event_payload=None)
    if op == "ai":
        scope = _sales_ai_scope(body, event_store, tenant_id)
        if scope is None or not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="sales"):
            return send_tracked(body, effects, env, text="ИИ недоступен: выберите бизнес с правом продаж.",
                                event_type=None, event_payload=None)
        business_id = scope or None
    sales_facts = flow_payloads(event_store, tenant_id=tenant_id, business_id=business_id, event_type="sales_pipeline@v1")
    st = sl.replay([p for p in sales_facts if not p.get("business_id")] if op == "ai" and not business_id else sales_facts)
    if body.pop("input_session", None) is True:  # one-shot «Продажи» button input: consumed by this decision
        effects.set_user_setting(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                                 tenant_id=tenant_id, user_id=required_str(body, "user_id"), key="sales:input", value={})

    done = partial(_flow_send, "sales_pipeline@v1", body, effects, env)

    if op == "inbound":
        return catalog_ops._sales_inbound(done, body, env, tenant_id=tenant_id, event_store=event_store, effects=effects)
    if op in followup_execution.FOLLOWUP_OPS:
        return followup_execution.dispatch_sales_followups(done, st, op, arg, now, body=body, effects=effects,
            env=env, tenant_id=tenant_id, event_store=event_store, lead_idempotency_path=lead_idempotency_path)
    try:
        if op == "add":
            ch = sl.add_lead(arg)
            if ch["lead_id"] in st.leads:
                return done("ℹ️ Такой лид уже есть: /leads")
            return done(f"🎯 Лид добавлен: {ch['name']}", ch)
        if op == "event":
            ch = sl.apply_event(st, arg)
            return done(f"🎯 {st.leads[ch['lead_id']].name}: {sl.LABELS[sl.Stage(ch['stage'])]}", ch)
        if op in {"retention", "reactivate"}:
            return catalog_ops._retention(done, st, op, arg, now, tenant_id=tenant_id,
                              event_store=event_store, business_id=business_id)
        if op == "reopen":
            ch = sl.reopen(st, arg)
            return done("🔄 Лид снова в работе", ch)
        if op == "next":
            ref, _, rest = arg.partition(" ")
            if rest.strip() == "-":  # donor clear_sales_next_action
                ch = sl.clear_next(st, ref)
                return done("⏰ Следующий шаг снят" if ch else "ℹ️ Следующего шага не было", ch)
            ch = sl.set_next(st, arg, now_ms=now, tz=business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or "")))
            return done("⏰ Следующий шаг записан", ch)
        if op == "assign":

            members = set(rr.team_roles_snapshot(event_store, tenant_id=tenant_id)) | {str(body.get("user_id") or "")}
            ch = sl.assign(st, arg, members=members - {""})
            if ch is None:
                return done("ℹ️ Без изменений")
            who = ch["assignee"]
            return done(f"👤 {st.leads[ch['lead_id']].name}: " + (f"ведёт {who}" if who else "ответственный снят"), ch)
        if op == "claim":
            ch = sl.claim_handoff(st, arg, user_id=str(body.get("user_id") or ""))
            name = sl.pick(st, arg.strip()).name
            return done(f"🙋 {name}: разговор у Вас" + ("" if ch else " (уже)"), ch)
        if op == "closed":
            rows = [f"• {x.name} — {sl.LABELS[x.stage]}" for x in sl.recent_closed(st)]
            return done("🗂 Недавно закрытые\n\n" + ("\n".join(rows) or "Пока нет."))
        if op == "handoffs":
            work = sl.handoff_work(st)
            rows = [f"• {x.name}" + (f" — ведёт {x.assignee}" if x.assignee else " — свободен") for x in work]
            return done(f"🙋 Ждут человека: {len(work)}\n\n" + ("\n".join(rows) or "Никого.") + "\n\nВзять: /lead_claim N")
        if op == "note":
            ch = sl.add_note(st, arg)
            return done("📝 Заметка сохранена", ch)
        if op == "ai":
            return catalog_ops._sales_ai(done, body, effects, st, arg, decision=env.decision, tenant_id=tenant_id, event_store=event_store, lead_idempotency_path=lead_idempotency_path, authorized=lambda: _sales_ai_scope(body, event_store, tenant_id) == (business_id or "") and _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="sales"))
        if op == "card":
            lead = sl.pick(st, arg)
            notes = "\n".join(f"• {n}" for n in lead.notes) or "Заметок нет."
            history = f"\n\n{lead.imported_history}" if lead.imported_history else ""
            return done( f"👤 {lead.name} ({lead.source or 'источник не указан'})\nСтадия: {sl.LABELS[lead.stage]}\n{notes}{history}" )
        if op == "due":
            due = sl.due_actions(st, now_ms=now)
            return done( "⏰ Пора сделать\n\n" + ("\n".join(f"• {x.name}: {x.next_action}" for x in due) or "Ничего не просрочено.") )
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    from application.business_flows.cockpit_sales import hub_markup

    return done(sl.render(st, now_ms=now), None, hub_markup())


__all__ = [ "handle_bookings", "handle_sales_pipeline", "handle_event_series", "handle_business_admin", "handle_business_ops_summary",
    "handle_offer_ladder",
    "handle_partners",
    "send_tracked",
]
