"""Handlers for event-sourced business flows (application.business_flows).

Each handler replays the flow from the Event Store, applies one pure
transition and records it as the tracked event of the delivered reply, so a
transition exists iff the user-visible receipt exists.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import Any

from application.business_flows import bot_provisioning as botprov
from application.business_flows import native_channels as nc
from application.business_flows.projection import bookings_facts, flow_payloads, flow_rows, scoped_flow_events
from application.organization.registry import business_timezone
from application.business_flows import bookings as bk
from application.business_flows import ladder as ld
from application.business_flows import partners as pt
from application.business_flows import admin as ad
from application.business_flows import sales as sl
from application.organization.registry import active_businesses
from core.admin import roles_read_model as rr
from runtime.execution.context import current_execution_business_id
from runtime.handler_impl.core.payloads import require_mapping, required_str
from runtime.handler_impl.domains import business_catalog_ops as catalog_ops
from runtime.handler_impl.domains.admin_ops import _card_outcome, _ads, _bookings_business_gate, _bookings_quarantine_note, _crm_lead_work, _tz_scope, member_businesses, render_admin_analytics
from runtime.handler_impl.domains.business_catalog_ops import (
    CATALOG_OPS,
    CHANNEL_OPS,
    COMMERCE_OPS,
    EVENT_OPS,
    FOLLOWUP_OPS,
    PANEL_OPS,
    PROMO_OPS,
    XP_OPS,
    _program_lesson_complete,
    _retention,
    _revenue_text,
    _sales_ai,
    _sales_inbound,
    _slot_with_offering,
    _visual,
    _visual_publish,
    channel_reminder_copies,
    notification_preferences,
    partner_quote_flow,
)
from runtime.handler_impl.domains.public_event_ops import MEDIA_OPS, PUB_OPS, _landing, media_op, public_event_op
from runtime.handlers.delivery_contract import delivery_kwargs

# Backward-compatible import; the only implementation is native_channels.messenger_connections.
_messenger_connections = nc.messenger_connections


def send_tracked( body, effects, env, *, text: str, event_type: str | None, event_payload: dict[str, Any] | None, ok: bool = True,
    reason: str = "",
    to_user_id: str | None = None,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tenant_id = required_str(body, "tenant_id")
    user_id = to_user_id or required_str(body, "user_id")
    tracked = dict(event_payload or {}) if event_type else None
    # Answer the button callback once, on the first message of this handler run.
    cbq = body.pop("callback_query_id", None) if isinstance(body, dict) else None
    if tracked is not None:
        tracked.update(tenant_id=tenant_id, user_id=user_id)
        # Business-scoped facts for multi-business views (sales; bookings with P5-7); legacy facts never migrate silently.
        if event_type in scoped_flow_events() and str(body.get("business_id") or "").strip():
            tracked["business_id"] = str(body["business_id"]).strip()
    delivery = effects.send_message(
        decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
        tenant_id=tenant_id, user_id=user_id, text=text,
        reply_markup=reply_markup, track_event_type=event_type, track_payload=tracked,
        **({"callback_query_id": str(cbq)} if cbq else {}),
        **delivery_kwargs(body),
    )
    return _card_outcome(delivery=delivery, ok=ok, reason=reason)


def _sales_send(body, effects, env, text, change=None, markup=None):
    kind = "sales_pipeline@v1" if change else None
    return send_tracked(body, effects, env, text=text, event_type=kind, event_payload=change, reply_markup=markup)


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def handle_bookings(payload, effects, env, *, event_store, now_ms: int | None = None):
    """Slots/bookings with pull reminders: due 24h/1h reminders ride on the participant's next reply."""

    body = require_mapping(payload or {})
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    op, arg, now = str(body.get("op") or "list"), str(body.get("arg") or "").strip(), now_ms or _now_ms()
    if gate := _bookings_business_gate(body, effects, env, event_store=event_store, op=op, send=partial(send_tracked, body, effects, env, event_type=None, event_payload=None)):
        return gate
    raw = flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1")
    facts = bookings_facts(raw, business_id=str(body.get("business_id") or ""))  # P5-7: one business; legacy quarantined
    slots = bk.replay(facts)
    open_slots = bk.upcoming(slots, now_ms=now, status="open")
    mine = bk.upcoming(slots, now_ms=now, customer_id=user_id)
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))  # P5-3
    if op == "dispatch":
        return _dispatch_reminders(body, effects, env, bk, slots, facts, now, tz)
    def done(text, change=None):
        return send_tracked( body, effects, env, text=text, event_type="bookings@v1" if change else None, event_payload=change, )

    if op in PROMO_OPS | CHANNEL_OPS | PANEL_OPS | EVENT_OPS:
        try:
            if op in PROMO_OPS:
                return catalog_ops._promotions( done, bk, op, arg, now, slots, facts, user_id=user_id, tenant_id=tenant_id, event_store=event_store, tz=tz, )
            if op in CHANNEL_OPS:
                return catalog_ops._event_channels( done, bk, op, arg, now, slots, facts,
                    user_id=user_id, platform=str(body.get("platform") or "telegram"), tz=tz,
                )
            if op in PANEL_OPS:
                return catalog_ops._panels( lambda text, _ch: done(text), bk, op, arg, now, slots, facts, tenant_id=tenant_id, event_store=event_store, business_id=str(body.get("business_id") or ""), tz=tz,
                )
            return catalog_ops._events( done, lambda text, uid: send_tracked(
                    body, effects, env, text=text, event_type=None, event_payload=None, to_user_id=uid,
                ),
                bk, op, arg, now, slots, tenant_id=tenant_id, event_store=event_store, tz=tz,
            )
        except ValueError as exc:
            marker = "📣" if op in PROMO_OPS else "🔗" if op in CHANNEL_OPS else "📅"
            return done(f"{marker} Не получилось: {exc}")
    pick = {"book": open_slots, "cancel": mine}.get(op, [])
    chosen = pick[int(arg) - 1] if arg.isdigit() and 0 < int(arg) <= len(pick) else None
    try:
        if op == "add_slot":
            change = _slot_with_offering(bk, arg, now, tenant_id=tenant_id, event_store=event_store, tz=tz)
            text = f"📅 Слот открыт: {bk.fmt(bk.replay([change])[change['slot_id']], tz)}"
        elif op == "book":
            change = bk.book(slots, chosen, customer_id=user_id, now_ms=now)
            text = f"✅ Вы записаны: {bk.fmt(chosen, tz)}\nНапомню {', '.join(l for _, l in bk.REMINDER_OFFSETS_MIN)} до начала."
        elif op == "cancel":
            change = bk.cancel(chosen, customer_id=user_id, now_ms=now)
            text = f"❎ Запись отменена: {bk.fmt(chosen, tz)}"
        elif op in ("home", "home_owner"):
            change = None
            nxt = f"Ближайшая запись: {bk.fmt(mine[0], tz)}" if mine else "Записей пока нет."
            text = ( f"🏠 Личный кабинет\n\n{nxt}\nСвободных слотов: {len(open_slots)}\n\n"
                "/slots — расписание · /book N — записаться\n/my_bookings — мои записи · /cancel_booking N — отменить\n"
                "/export_data — мои данные · /delete_my_data — удалить данные"
            )
            if op == "home_owner":
                text += _bookings_quarantine_note(raw, facts is raw, tenant_id=tenant_id, actor=user_id, event_store=event_store)
                text += catalog_ops._owner_journey(bk, slots, tenant_id=tenant_id, event_store=event_store)
        else:
            change = None
            rows = mine if op == "mine" else open_slots
            head = "🗓 Мои записи" if op == "mine" else "📅 Свободные слоты (записаться: /book N)"
            text = head + "\n\n" + ("\n".join(f"{i}. {bk.fmt(s, tz)}" for i, s in enumerate(rows, 1)) or "Пока пусто.")
    except ValueError as exc:
        return send_tracked(body, effects, env, text=f"📅 Не получилось: {exc}", event_type=None, event_payload=None)
    due = [d for d in bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts)) if d[0].customer_id == user_id]
    if due and change is None:
        slot, minutes, label = due[0]
        text = f"⏰ Напоминание ({label}): {bk.fmt(slot, tz)}\n\n" + text
        change = {"step": "reminder_sent", "slot_id": slot.slot_id, "minutes": minutes, "revision": slot.revision}
    return done(text, change)


def _dispatch_reminders(body, effects, env, bk, slots, facts, now, tz):
    """Push every due 24h/3h/15m reminder to its participant; each delivery records its own idempotent fact."""
    due = bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts))
    delivered = 0
    for slot, minutes, label in due:
        rtext = channel_reminder_copies(effects, env, body, facts, bk, slot, minutes, label, tz)
        out = send_tracked( body, effects, env, text=rtext, event_type="bookings@v1", event_payload={ "step": "reminder_sent",
                "slot_id": slot.slot_id,
                "minutes": minutes,
                "revision": slot.revision,
                "push": True,
            },
            to_user_id=slot.customer_id,
        )
        delivered += bool((out or {}).get("ok", True))
    text = f"⏰ Напоминаний отправлено: {delivered} из {len(due)}."
    return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None)


def handle_partners(payload, effects, env, *, event_store):
    """Owner partner search: add candidates, rank against goal terms (advisory, never contacts anyone)."""
    from html import escape


    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "rank"), str(body.get("arg") or "").strip()
    facts = flow_payloads(event_store, tenant_id=tenant_id, event_type="partners@v1")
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
        def reply(text, fact=None):
            return send_tracked(body, effects, env, text=text,
                                event_type="partners@v1" if fact else None, event_payload=fact)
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
        # Owner-initiated draft only; no partner send, no price acceptance.
        from application.business_flows import admin as admin_flows
        from application.business_flows import sales_ai as sales_ai_policy
        from runtime.platform.config.env_flags import env_str

        ref, sep, incoming = arg.partition("|")
        ref, incoming = ref.strip(), incoming.strip()
        if ref not in known or not sep or not incoming:
            return send_tracked(body, effects, env,
                                text="Формат: /partner_ai ID | сообщение партнёра",
                                event_type=None, event_payload=None, reply_markup=partner_markup)
        settings = admin_flows.replay(flow_payloads(
            event_store, tenant_id=tenant_id, event_type="business_admin@v1"
        )).settings
        provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
        try:
            mode = sales_ai_policy.egress_permit(settings, provider)
            clean, redacted = sales_ai_policy.prepare_text(incoming, mode=mode)
        except PermissionError as exc:
            return send_tracked(body, effects, env, text=f"🔒 {exc}",
                                event_type=None, event_payload=None, reply_markup=partner_markup)
        candidate = known[ref]
        system = (
            "Ты помощник владельца бизнеса по партнёрствам. Подготовь один краткий "
            "вежливый черновик ответа на русском языке. Никогда не обещай деньги, "
            "процент, скидку, публикацию или заключение сделки. Не утверждай, "
            "что цена одобрена. Если спрашивают о цене, запроси точные условия "
            "и скажи, что решение принимает владелец. Не выдумывай факты."
        )
        result = effects.marketing_llm_complete(
            decision_id=str(env.decision.decision_id),
            correlation_id=str(env.decision.correlation_id),
            admin_id=str(body.get("user_id") or "owner"),
            system=system,
            user=f"Кандидат: {candidate.name[:120]}\nВходящее сообщение: {clean[:1000]}",
        )
        if not isinstance(result, dict) or not result.get("ok"):
            message = "⚠️ ИИ-провайдер недоступен. Письмо не отправлено."
        else:
            draft_text = str(result.get("text") or "").strip()[:2500]
            message = ("🤖 Черновик ответа партнёру (НЕ отправлен):\\n\\n" + draft_text
                       + ("\\n\\nКонтакты скрыты перед ИИ." if redacted else "")) if draft_text else "⚠️ ИИ не вернул текст."
        return send_tracked(body, effects, env, text=message,
                            event_type=None, event_payload=None, reply_markup=partner_markup)
    if op in {"quote", "quotes", "approve_quote", "reject_quote"}:
        return partner_quote_flow(
            op, arg, facts, known, partner_markup, tenant_id=tenant_id,
            event_store=event_store, user_id=required_str(body, "user_id"),
            done=lambda text, change, markup: send_tracked(
                body, effects, env, text=text, event_type="partners@v1" if change else None,
                event_payload=change, reply_markup=markup,
            ),
        )
    if op in {"campaign", "ref_result"}:
        text, ch = catalog_ops._partner_growth(pt, op, arg, tenant_id, known, flow_payloads(event_store, tenant_id=tenant_id, event_type="partners@v1"))
        return send_tracked(body, effects, env, text=text, event_type="partners@v1" if ch else None, event_payload=ch)
    if op in {"status", "pitch", "ref"}:
        text, change = pt.partner_card(known, op, arg, tenant_id, facts)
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
    steps, _ = ld.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1"))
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


def _cat_replay(rows):
    from application.business_flows import catalog as ct

    return ct.replay(rows)


def _cockpit(body, effects, env, future, steps, facts, now, team=None, timed=None, *, tz):
    """Owner cockpit screens (cpm:*) over the same projections; buttons re-enter this action."""
    # Keep this single import statement: each module is used only by the cockpit
    # projection, which has one canonical owner. Do not introduce ten imports.
    # isort: off
    from application.business_flows import (
        admin as ad, bookings as bk, cockpit as cp,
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
        sales_rows=timed("sales_pipeline@v1") if timed else [],
        external_product_facts=facts("business_admin@v1"),
        business_id=current_execution_business_id(),
        team=team or {},
        catalog=_cat_replay(facts("business_admin@v1")),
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
            change = cs.mutation(parsed.args, snap.sales)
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
    return send_tracked( body, effects, env, text=prefix + text, event_type=event_type, event_payload=change, reply_markup=cp.markup(rows),
    )

def _actor_permits(body: dict, *, event_store, tenant_id: str, permission: str) -> bool:
    """Re-check a signed request against durable roles; ignore client UX roles."""
    from core.admin.roles_read_model import roles_for_user
    from core.users.roles import permissions_for
    from runtime.platform.config.env_flags import env_csv

    actor = str(body.get("user_id") or "").strip()
    if not actor or not tenant_id:
        return False
    try:
        platform_admin = actor in set(env_csv("ADMIN_USER_IDS")) | set(env_csv("ADMIN_IDS"))
        roles = roles_for_user(event_store, tenant_id=tenant_id, user_id=actor)
        return permission in permissions_for(
            is_platform_admin=platform_admin, roles=roles,
        )
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return False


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

    sales_scope = str(body.get("business_id") or "").strip() or None

    def facts(event_type: str) -> list[dict]:
        return flow_payloads(event_store, tenant_id=tenant_id, event_type=event_type,
                             business_id=sales_scope if event_type == "sales_pipeline@v1" else None)

    slots = bk.replay(facts("bookings@v1"))
    future = bk.upcoming(slots, now_ms=now)
    booked = [s for s in future if s.status == "booked"]
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))  # P5-3
    steps, _ = ld.replay(facts("offer_ladder@v1"))
    if str(body.get("op") or "") == "cockpit":
        from core.users.roles import cockpit_permission

        permission = cockpit_permission(str(body.get("arg") or "cpm:menu"))
        if not _actor_permits(body, event_store=event_store, tenant_id=tenant_id,
                              permission=permission):
            return send_tracked(
                body, effects, env, text="Доступ к этому разделу запрещён.",
                event_type=None, event_payload=None, ok=False, reason="forbidden",
            )

        team = { "roles": rr.team_roles_snapshot(event_store, tenant_id=tenant_id),
            "perms": rr.team_perms_snapshot(event_store, tenant_id=tenant_id),
        }
        return _cockpit( body, effects, env, future, steps, facts, now, team,
            timed=lambda et: flow_rows(event_store, tenant_id=tenant_id, event_type=et,
                                      business_id=sales_scope if et == "sales_pipeline@v1" else None),
            tz=tz,
        )
    if str(body.get("op") or "") in ("outcomes", "trace", "economics", "journey"):
        text = _revenue_text(str(body.get("op")), str(body.get("arg") or "").strip(), now, event_store, tenant_id)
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


def handle_business_admin(payload, effects, env, *, event_store, settings_gateway=None, organization_idempotency_path=None, now_ms: int | None = None, vault=None):
    """Owner admin ops (settings, autopilot, prices, recorded payments/refunds, approvals)."""

    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "summary"), str(body.get("arg") or "").strip()
    admin_facts = flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
    st = ad.replay(admin_facts)

    def done(text, change=None):
        return send_tracked( body, effects, env, text=text, event_type="business_admin@v1" if change else None, event_payload=change )

    if op in {"organization_show", "organization_create", "organization_name", "organization_type"}:
        text, markup = catalog_ops._organization_settings( event_store=event_store, idempotency_path=organization_idempotency_path,
            body=body, tenant_id=tenant_id, op=op, arg=arg,
            decision_id=env.decision.decision_id,
        )
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None, reply_markup=markup)
    if op in {"notifications_show", "notifications_toggle", "notifications_level"}:
        if not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage"):
            return send_tracked(body, effects, env, text="Доступ запрещён.", event_type=None, event_payload=None, ok=False, reason="forbidden")
        try:
            text, markup = notification_preferences(settings_gateway=settings_gateway, tenant_id=tenant_id,
                                                     user_id=required_str(body, "user_id"), operation=op)
        except (RuntimeError, ValueError):
            text, markup = "🔔 Настройки не сохранены. Попробуйте ещё раз.", None
        return send_tracked(body, effects, env, text=text, event_type=None, event_payload=None, reply_markup=markup)
    if op == "program_lesson_complete":
        return _program_lesson_complete(body, env, event_store=event_store, idempotency_path=organization_idempotency_path, arg=arg)
    if op in XP_OPS:
        scope = current_execution_business_id()
        if (op.startswith("xp_uiii_") and not scope) or scope and (scope not in member_businesses(event_store, tenant_id=tenant_id, actor=required_str(body, "user_id"))
                      or not _actor_permits(body, event_store=event_store, tenant_id=tenant_id, permission="business_manage")):
            return {"ok": False, "status": "rejected", "reason": "xp_business_access_denied"}
        from crm.customer_registry import CustomerRegistry

        def xp_done(text, change=None, markup=None):
            if scope and change and (change.get("step") == "xp_bound" or change.get("step") == "xp_uiii_rights" and change.get("allowed") or change.get("observation")):
                if not CustomerRegistry.is_active_customer(event_store, tenant_id=tenant_id, business_id=scope,
                                                           customer_id=str(change.get("customer_id") or "")):
                    return {"ok": False, "status": "rejected", "reason": "xp_customer_inactive"}
            return send_tracked(body, effects, env, text=text, event_type="business_admin@v1" if change else None, event_payload=change, reply_markup=markup)

        try:
            from runtime.handler_impl.domains.admin_ops import _external_products
            return _external_products(xp_done, op, arg, admin_facts, tenant_id=tenant_id, body=body, now_ms=now_ms or _now_ms(), vault=vault)
        except ValueError as exc:
            return done(f"🔌 Не получилось: {exc}")
    try:
        if op == "setting":
            if "=" not in arg:
                return done("\n".join(f"{k} = {v}" for k, v in sorted(st.settings.items())) or "⚙️ Настроек пока нет.")
            ch = ad.set_setting(st, arg)
            return done(f"⚙️ {ch['key']} = {ch['value']}", ch)
        if op == "customer_archive":

            slots = bk.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1"))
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
            return done(f"✅ Решение записано: {ch['status']}", ch)
        if op in {"invites", "invite_new", "join"}:
            from application.business_flows import invites as iv

            facts_ = admin_facts
            invs, now = iv.replay(facts_), now_ms or _now_ms()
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

            facts_ = admin_facts
            pols, now = apol.replay(facts_), now_ms or _now_ms()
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
        if op in CATALOG_OPS:
            facts_ = admin_facts
            return catalog_ops._catalog(done, op, arg, facts_, now_ms or _now_ms(), **_tz_scope(body, event_store, organization_idempotency_path, env))
        if op in COMMERCE_OPS:
            return catalog_ops._commerce(done, body, st, op, arg, tenant_id=tenant_id, event_store=event_store)
        if op.startswith("ad_"):

            return _ads( body, done, st, op, arg, flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"),
                lambda: sl.replay(flow_payloads(event_store, tenant_id=tenant_id,
                                               business_id=str(body.get("business_id") or "").strip() or None,
                                               event_type="sales_pipeline@v1")), effects=effects, env=env,
            )
        if op == "audit":
            facts_ = admin_facts
            return done( "🧾 Журнал действий владельца\n" + "\n".join(ad.audit_lines(facts_, limit=int(arg) if arg.isdigit() else 20)) )
        if op.startswith("post"):
            from application.business_flows import publications as pb

            pubs, now = ( pb.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")), now_ms or _now_ms(), )
            tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))
            if op == "posts":
                due = pb.due(pubs, now_ms=now)
                return done( "🗓 Календарь публикаций\n" + "\n".join(pb.calendar_lines(pubs, tz=tz))
                    + (f"\n⏰ Пора опубликовать: {len(due)}" if due else "")
                )
            if op == "post_add":
                ch = pb.draft(pubs, arg, now_ms=now)
                return done("📝 Черновик сохранён" if ch else "📝 Такой черновик уже есть", ch)
            if op == "post_schedule":
                ch = pb.schedule(pubs, arg, now_ms=now, tz=tz)
                return done(f"🗓 Запланировано на {pb.fmt_ts(ch['at_ms'], tz)} {bk.zone_label(tz)} (опубликуете вы сами — напомню в /posts)", ch)
            ch = pb.transition(pubs, op.removeprefix("post_"), arg, now_ms=now)
            return done( { "post_unschedule": "↩️ Снято с расписания", "post_publish": "✅ Отмечено как опубликованное",
                    "post_retire": "🗄 В архиве",
                }[op]
                if ch
                else "🗄 Уже в архиве",
                ch,
            )
        if op == "approvals":
            rows = [ad.format_approval(i, a) for i, a in enumerate(st.approvals.values(), 1)]
            return done("🧾 Действия автоматизации на подтверждение\n" + ("\n".join(rows) or "Нет запросов."))
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    return done(ad.render_summary(st))


def _markup(rows):
    from application.business_flows import cockpit as cp

    return cp.markup(rows)


def handle_event_series(payload, effects, env, *, event_store, now_ms: int | None = None):
    """Warm-ups before booked events and opt-in sales follow-ups after them (event_series@v1)."""
    from application.business_flows import event_series as es
    from application.business_flows import event_wizard as wz

    body = require_mapping(payload or {})
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    op, arg, now = str(body.get("op") or "preview"), str(body.get("arg") or "").strip(), now_ms or _now_ms()

    def facts(event_type: str) -> list[dict]:
        return flow_payloads(event_store, tenant_id=tenant_id, event_type=event_type)

    st, slots = es.replay(facts("event_series@v1")), bk.replay(facts("bookings@v1"))
    tz = business_timezone(event_store, tenant_id=tenant_id, business_id=str(body.get("business_id") or ""))  # P5-3

    def done(text, change=None):
        return send_tracked( body, effects, env, text=text, event_type="event_series@v1" if change else None, event_payload=change )

    try:
        if op in PUB_OPS:
            return public_event_op(op, arg, body=body, effects=effects, env=env, facts=facts, done=done, now_ms=now)
        if op in MEDIA_OPS:
            return media_op(op, arg, body=body, effects=effects, env=env, facts=facts, done=done, now_ms=now)
        if op == "landing":
            return _landing(body, effects, env, facts, slots, arg, done, tz=tz)
        if op == "visual_publish":
            return _visual_publish(body, facts, arg, done)
        if op == "visual":
            return _visual(body, effects, env, facts, arg, done, now_ms=now, event_store=event_store)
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
            return send_tracked( body, effects, env, text=text, event_type="event_series@v1", event_payload=ch, reply_markup=_markup(rows),
            )
        if op == "wizard":
            if gate := _bookings_business_gate(body, effects, env, event_store=event_store, op=op, send=partial(send_tracked, body, effects, env, event_type=None, event_payload=None)):
                return gate  # P5-7: the wizard writes bookings slots -> same trusted business scope
            title = wz.draft_title(facts("event_series@v1"), user_id)
            text, rows, result = wz.step(title, arg, now_ms=now, tz=tz)
            if result is None:
                return send_tracked( body, effects, env, text=text, event_type=None, event_payload=None, reply_markup=_markup(rows), )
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
            st = es.replay(facts("event_series@v1"))
            if not arg.strip():
                return done(es.followup_status(st), None)
            ch = es.followup_settings(st, arg)
            st2 = es.replay([*facts("event_series@v1"), ch])
            return done(es.followup_status(st2), ch)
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
                out = send_tracked( body, effects, env, text=m["text"], event_type="event_series@v1",
                    event_payload={"step": "series_sent", "key": m["key"], "kind": m["kind"]},
                    to_user_id=m["to"],
                )
                sent += bool((out or {}).get("ok", True))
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
        return _crm_lead_work(body, effects, env, event_store=event_store, lead_idempotency_path=lead_idempotency_path, op=op, arg=arg,
                              send=send_tracked)
    business_id = str(body.get("business_id") or "").strip() or None
    from config.env_flags import env_bool

    if op == "legacy_attribute":
        from application.business_flows.projection import LEGACY_ATTRIBUTED, legacy_attribution, legacy_quarantine, legacy_quarantine_enabled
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
    st = sl.replay(flow_payloads(event_store, tenant_id=tenant_id, business_id=business_id, event_type="sales_pipeline@v1"))
    if body.pop("input_session", None) is True:  # one-shot «Продажи» button input: consumed by this decision
        effects.set_user_setting(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                                 tenant_id=tenant_id, user_id=required_str(body, "user_id"), key="sales:input", value={})

    def done(text, change=None):
        return send_tracked( body, effects, env, text=text, event_type="sales_pipeline@v1" if change else None, event_payload=change )

    if op == "inbound":
        return _sales_inbound(done, body, env, tenant_id=tenant_id, event_store=event_store)
    if op in FOLLOWUP_OPS:

        from application.business_flows.followup_execution import expected_delivery_key, outcome, receipt_outcome, reserve_followup

        # Reconciliation is read-only at the provider boundary. Never dispatch
        # an operation whose previous acceptance is uncertain.
        if op == "followup_dispatch":
            from runtime.platform.delivery_state import get_receipt

            scope = str(body.get("business_id") or "").strip()
            for lead in st.leads.values():
                if not scope or not lead.followup_pending_id or not lead.followup_pending_key or not lead.followup_pending_recipient:
                    continue
                fact = receipt_outcome(get_receipt(lead.followup_pending_key),
                    tenant_id=tenant_id, business_id=scope, recipient=lead.followup_pending_recipient,
                    delivery_key=lead.followup_pending_key)
                if fact is not None:
                    effects.track_event(decision_id=env.decision.decision_id,
                        correlation_id=env.decision.correlation_id, user_id=lead.followup_pending_recipient,
                        event_type="sales_pipeline@v1", payload={**fact, "business_id": scope,
                            "tenant_id": tenant_id, "user_id": lead.followup_pending_recipient,
                            "lead_id": lead.lead_id, "followup_id": lead.followup_pending_id})

        def dispatch(lead):
            # No cross-provider guesses and no group-chat delivery. Legacy
            # Telegram coordinates do not prove a specific provider account.
            scope = str(body.get("business_id") or "").strip()
            if not scope or lead.source != "telegram" or not lead.customer_id.isdecimal():
                return "blocked"
            if lead.conversation_ref != lead.customer_id or not lead.provider_account_id:
                return "blocked"
            native_context = {"_provider_native": {"provider_key": "telegram_bot", "business_id": scope,
                "chat_id": lead.conversation_ref, "provider_account_id": lead.provider_account_id}}
            delivery_key = expected_delivery_key(decision_id=env.decision.decision_id,
                correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
                business_id=scope, lead=lead, track_payload=native_context)
            if not delivery_key:
                return "blocked"
            may_send, original_key = reserve_followup(lead_idempotency_path, tenant_id, scope, lead, delivery_key)
            if not original_key:
                return "pending"
            delivery_key = original_key
            base = {"lead_id": lead.lead_id, "followup_id": lead.followup_id,
                    "business_id": scope, "tenant_id": tenant_id, "user_id": lead.customer_id}
            def record(fact):
                return effects.track_event(decision_id=env.decision.decision_id,
                    correlation_id=env.decision.correlation_id, user_id=lead.customer_id,
                    event_type="sales_pipeline@v1", payload={**base, **fact})
            recorded = record({"step": "followup_started", "delivery_key": delivery_key, "recipient": lead.customer_id})
            if not isinstance(recorded, dict) or recorded.get("ok") is not True:
                return "pending"
            if not may_send:
                from runtime.platform.delivery_state import get_receipt
                fact = receipt_outcome(get_receipt(delivery_key), tenant_id=tenant_id,
                    business_id=scope, recipient=lead.customer_id, delivery_key=delivery_key)
                if fact is None:
                    return "pending"
                saved = record(fact)
                return "settled" if isinstance(saved, dict) and saved.get("ok") is True else "pending"
            try:
                delivery = effects.send_message(decision_id=env.decision.decision_id,
                    correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
                    business_id=scope, user_id=lead.customer_id, text=lead.followup_text,
                    channel=lead.source, track_payload=native_context)
            except Exception:
                delivery = None
            fact = outcome(delivery)
            if fact.get("delivery_key") != delivery_key:
                fact = {"step": "followup_pending", "reason": "receipt_key_unconfirmed",
                        "delivery_key": delivery_key}
            saved = record(fact)
            return "settled" if (fact["step"] == "followup_settled" and
                                 isinstance(saved, dict) and saved.get("ok") is True) else "pending"

        return catalog_ops._followups(done, st, op, arg, now, tenant_id=tenant_id,
                                      event_store=event_store, business_id=str(body.get("business_id") or ""),
                                      dispatch=dispatch)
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
            return _retention(done, st, op, arg, now, tenant_id=tenant_id,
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
            send = partial(_sales_send, body, effects, env)
            return _sales_ai(send, body, effects, st, arg, decision=env.decision, tenant_id=tenant_id, event_store=event_store)
        if op == "card":
            lead = sl.pick(st, arg)
            notes = "\n".join(f"• {n}" for n in lead.notes) or "Заметок нет."
            return done( f"👤 {lead.name} ({lead.source or 'источник не указан'})\nСтадия: {sl.LABELS[lead.stage]}\n{notes}" )
        if op == "due":
            due = sl.due_actions(st, now_ms=now)
            return done( "⏰ Пора сделать\n\n" + ("\n".join(f"• {x.name}: {x.next_action}" for x in due) or "Ничего не просрочено.") )
    except ValueError as exc:
        return done(f"⚠️ Не получилось: {exc}")
    from application.business_flows.cockpit_sales import hub_markup

    return _sales_send(body, effects, env, sl.render(st, now_ms=now), None, hub_markup())


__all__ = [ "handle_bookings", "handle_sales_pipeline", "handle_event_series", "handle_business_admin", "handle_business_ops_summary",
    "handle_offer_ladder",
    "handle_partners",
    "send_tracked",
]
