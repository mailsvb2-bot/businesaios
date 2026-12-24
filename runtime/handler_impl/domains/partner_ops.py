"""Partner handler ownership; existing authorization and delivery boundaries are injected.

One partner contour owns contacts, quotes, referral landing and growth presentation.  No
second executor, transport, event store or decision authority is introduced here.
"""
from __future__ import annotations

from datetime import UTC, datetime
from functools import partial

from application.business_flows import bookings as bk
from application.business_flows import partners as pt
from application.business_flows import projection
from application.business_flows import sales_ai as sa
from application.business_flows.projection import flow_payloads
from application.organization.registry import active_businesses
from runtime.handler_impl.core.payloads import require_mapping, required_str
from runtime.platform.config.env_flags import env_str


def _partner_sources(body, active):
    from runtime.execution.context import current_execution_business_id
    bound, requested = current_execution_business_id(), str(body.get("business_id") or "")
    return [] if bound and requested and bound != requested else [scope for scope in ([bound or requested] if bound or requested else active) if scope in active]



def partner_contact_scope(body, store, active, op, arg):
    """Public conversation must be uniquely tied to an existing invitation or contact."""
    from hashlib import sha256

    from application.business_flows import partners as pt
    tenant, actor = body["tenant_id"], body["user_id"]
    matches = []
    for scope in _partner_sources(body, active):
        facts = projection.flow_payloads(store, tenant_id=tenant, event_type="partners@v1", business_id=scope)
        if (op == "join" and any(f.get("token_hash") == sha256(arg.encode()).hexdigest() for f in facts if f.get("step") == "partner_invited")) or (op != "join" and actor in pt.bound_contacts(facts).values()):
            matches.append(scope)
    return matches[0] if len(matches) == 1 else None



def partner_referral_landing(body, effects, env, store, op, arg, now, *, send, booking_reply):
    """Verified private Telegram referral -> one CRM visitor -> canonical booking."""
    import re
    from functools import partial

    from application.business_flows import partners as pt
    from application.business_flows.cockpit import markup
    from application.business_flows.owner_booking_journey import connect_storefront_customer
    from application.organization.registry import business_timezone
    from core.admin.roles_read_model import platform_admin, role_bindings

    tenant, actor = body["tenant_id"], body["user_id"]
    token, _, ref = arg.partition(":")
    if body.get("channel", "telegram") != "telegram" or body.get("source_chat_id") != actor or not actor.isascii() or not actor.isdecimal() or not re.fullmatch(r"cpg_[a-f0-9]{12}", token):
        return {"ok": False, "reason": "referral_private_telegram_required"}
    active = active_businesses(store, tenant_id=tenant)
    matches = []
    for scope in _partner_sources(body, active):
        if partner := pt.resolve_referral(pt.replay(projection.flow_payloads(store, tenant_id=tenant, event_type="partners@v1", business_id=scope)), tenant, token[4:], scope):
            matches.append((scope, partner.partner_id))
    if len(matches) != 1:
        return send("Партнёрская ссылка недействительна или больше недоступна.")
    business, partner_id = matches[0]
    grants = role_bindings(store, tenant_id=tenant, user_id=actor)
    if platform_admin(actor) or grants.get("") or grants.get(business):
        return send("Это ссылка Вашего бизнеса. Просмотр сотрудником не считается переходом.")
    body["business_id"] = business
    read = partial(projection.flow_payloads, store, tenant_id=tenant, event_type="bookings@v1", business_id=business)
    facts = read()
    visit = next((p for p in facts if p.get("step") == "partner_referral_opened" and p.get("partner_id") == partner_id and p.get("customer_id") == actor and p.get("crm_customer_id")), None)
    if op == "referral_open" and visit is None:
        def ensure(**kw):
            ids = effects.ensure_customer_identity(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                tenant_id=tenant, business_id=business, **kw)
            if not (ids or {}).get("ok") or not ids.get("customer_id"):
                raise LookupError("referral_customer_unverified")
            return ids["customer_id"]
        leads = partial(projection.flow_payloads, store, tenant_id=tenant, event_type="sales_pipeline@v1", business_id=business)
        try:
            link, lead = connect_storefront_customer(leads(), staff_user_ids=(), business_active=True, business_name=active[business],
                telegram_user_id=int(actor), display_name=None, ensure_customer=ensure)
        except (ValueError, LookupError):
            return {"ok": False, "reason": "referral_customer_unverified"}
        if lead:
            lead.update(business_id=business, tenant_id=tenant, origin="partner_referral", campaign_ref=partner_id)
            effect = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                user_id=actor, event_type="sales_pipeline@v1", payload=lead)
            if not (effect or {}).get("ok") or not any(all(p.get(k) == v for k, v in lead.items()) for p in leads()):
                return {"ok": False, "reason": "referral_lead_not_recorded"}
        visit = dict(step="partner_referral_opened", business_id=business, tenant_id=tenant,
                     partner_id=partner_id, customer_id=actor, crm_customer_id=link["customer_id"])
        recorded = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
            user_id=actor, event_type="bookings@v1", payload=visit)
        if not (recorded or {}).get("ok") or not any(all(p.get(k) == v for k, v in visit.items()) for p in read()):
            return {"ok": False, "reason": "referral_visit_not_recorded"}
    if visit is None:
        return send("Сначала откройте партнёрскую ссылку.")
    slots = bk.replay(read())
    opens = bk.upcoming(slots, now_ms=now, status="open")
    tz = business_timezone(store, tenant_id=tenant, business_id=business)
    selection = partial(bk.selection_ref, tenant_id=tenant, business_id=business, customer_id=actor, operation="book")
    if op == "referral_open":
        return send(f"{active[business]}\nВы пришли по рекомендации. Сам переход не считается результатом.\n" +
            ("Выберите время:" if opens else "Свободного времени сейчас нет."),
            markup=markup([[(bk.fmt(slot, tz)[:54], f"bk:ref:{token[4:]}:{selection(slot)}")] for slot in opens[:12]]))
    chosen = next((slot for slot in opens if selection(slot) == ref), None)
    try:
        change = {**bk.book(slots, chosen, customer_id=actor, now_ms=now), "partner_id": partner_id}
    except ValueError as exc:
        return send("Запись недоступна: " + bk.booking_error(exc))
    return booking_reply(send, body, effects, env, store, "✅ Вы записаны: " + bk.fmt(chosen, tz), change)



def partner_referral_link(text):
    import re

    from application.business_flows.bot_provisioning import normalize_username
    try:
        username = normalize_username(env_str("PUBLIC_BOT_USERNAME", "") or env_str("BOT_USERNAME", ""))
    except ValueError:
        return text
    return re.sub(r"/start (cpg_[a-f0-9]{12})", rf"https://t.me/{username}?start=\1", text, count=1)



def _partner_growth(pt, op, arg, tenant_id, known, facts):
    """Confirmed referral results."""

    try:
        tok, _, key = arg.partition(" ")  # ref_TOKEN ключ_результата
        ch = pt.record_referral_result(known, facts, tenant_id, tok, key)
        return ("✅ Результат партнёра учтён." if ch else "ℹ️ Этот результат уже учтён."), ch
    except (ValueError, LookupError) as exc:
        return f"🤝 Не получилось: {exc}", None



_SEARCH_REFUSALS = {
    "disabled": "Поиск партнёров выключен (BAI_PARTNER_DISCOVERY_ENABLED)",
    "credential_missing": "Нет ключа ВКонтакте: подключите сообщество или задайте BAI_VK_SEARCH_ACCESS_TOKEN",
    "vk_5": "ВКонтакте не принял ключ", "vk_15": "ВКонтакте не разрешает поиск этому ключу",
    "vk_27": "Ключ сообщества не подходит для поиска: нужен ключ пользователя (BAI_VK_SEARCH_ACCESS_TOKEN)",
}


def _partner_campaign(arg, facts, known, body, effects, env, *, event_store, tenant_id, business_id, send):
    """/partner_campaign Название | N | слова: search, scoring and a prepared offer per candidate. Nobody is contacted."""
    from application.business_flows import catalog as cg

    name, n, words = (x.strip() for x in (arg.split("|") + ["", ""])[:3])
    started = pt.start_campaign(name, int(n) if n.isdigit() else 50, today=datetime.now(UTC).date().isoformat())
    profile = cg.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id or None))
    offerings = [x.title for x in profile.offerings.values()]

    def discover(terms, limit):
        search = getattr(effects, "discover_partners", None)
        if search is None:
            raise LookupError("Поиск партнёров не подключён в этом исполнителе")
        out = search(decision_id=str(env.decision.decision_id), correlation_id=str(env.decision.correlation_id), tenant_id=tenant_id,
                                        business_id=business_id or tenant_id, user_id=str(body["user_id"]), terms=terms, limit=limit)
        if not out.get("ok"):
            raise LookupError(_SEARCH_REFUSALS.get(out.get("reason"), "ВКонтакте сейчас не отвечает"))
        return [f"{' '.join(x['name'].replace('|', ' ').split())} | {', '.join([*x['terms'], 'vk'])} | | public | {x['url']}" for x in out["items"]]

    try:
        found = pt.run_campaign([*facts, started], started["campaign_id"], discover, goal_terms=[w.strip() for w in words.split(",") if w.strip()],
                                activity=profile.activity, offerings=offerings, business=profile.activity or "наш проект", min_fit=30.0)
    except LookupError as exc:
        return send(f"🤝 Кампания «{started['name']}» (цель {started['target_count']}) сохранена. {exc}. Кандидатов можно добавить вручную: /partner_add", started)
    fresh = {f["partner_id"]: f for f in found if f["step"] == "partner_added" and f["partner_id"] not in known}
    packs = {f["partner_id"] for f in facts if f.get("step") == "partner_pack_prepared"}
    for fact in (started, *fresh.values(), *(f for f in found if f["step"] == "partner_pack_prepared" and f["partner_id"] not in packs)):
        saved = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id, user_id=str(body["user_id"]),
                                    event_type="partners@v1", payload={**fact, "tenant_id": tenant_id, "user_id": str(body["user_id"]), "business_id": business_id})
        if not (saved or {}).get("ok"):
            return send("⚠️ Не все найденные партнёры сохранены. Повторите команду: сохранённые не задвоятся.", None)
    rows = "\n".join(f"• {f['name']} [{pid}] {f['contact']}" for pid, f in list(fresh.items())[:15])
    return send(f"🤝 Кампания «{started['name']}»: новых кандидатов — {len(fresh)}.\n{rows or 'Новых подходящих сообществ нет.'}\n\n"
                "Для каждого подготовлено предложение: /partner_pitch ID. Никому ничего не отправлено.", None)


def partner_ai_draft(arg, known, settings, body, effects, env, *, send):
    """Owner-initiated partner draft using the same scoped sales AI consent."""
    ref, sep, incoming = (x.strip() for x in arg.partition("|"))
    if ref not in known or not sep or not incoming:
        return send("Формат: /partner_ai ID | сообщение партнёра")
    provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
    try:
        mode = sa.egress_permit(settings, provider)
        clean, redacted = sa.prepare_text(incoming, mode=mode)
    except PermissionError as exc:
        return send(f"🔒 {exc}")
    system = ("Ты помощник владельца бизнеса по партнёрствам. Подготовь один краткий "
              "вежливый черновик ответа на русском языке. Никогда не обещай деньги, "
              "процент, скидку, публикацию или заключение сделки. Не утверждай, "
              "что цена одобрена. Если спрашивают о цене, запроси точные условия "
              "и скажи, что решение принимает владелец. Не выдумывай факты.")
    result = effects.marketing_llm_complete(decision_id=str(env.decision.decision_id),
        correlation_id=str(env.decision.correlation_id), admin_id=str(body.get("user_id") or "owner"),
        system=system, user=f"Кандидат: {known[ref].name[:120]}\nВходящее сообщение: {clean[:1000]}")
    if not isinstance(result, dict) or not result.get("ok"):
        return send("⚠️ ИИ-провайдер недоступен. Письмо не отправлено.")
    draft_text = str(result.get("text") or "").strip()[:2500]
    return send(("🤖 Черновик ответа партнёру (НЕ отправлен):\\n\\n" + draft_text
                 + ("\\n\\nКонтакты скрыты перед ИИ." if redacted else "")) if draft_text else "⚠️ ИИ не вернул текст.")



def partner_quote_flow(op, arg, facts, known, partner_markup, *, tenant_id, event_store, user_id, done, business_id=None):
    if op in {"quote", "quotes", "approve_quote", "reject_quote"}:
        from application.business_flows import partners as ct
        try:
            if op == "quote":
                # /partner_quote partner_id | amount_in_kopecks | RUB | deliverables
                items = [item.strip() for item in arg.split("|", 3)]
                if len(items) != 4:
                    raise ValueError("format: /partner_quote ID | копейки | RUB | условия")
                if items[0] not in known:
                    raise LookupError("partner_not_found")
                change = ct.create_quote(*items, business_id=business_id or "")
                if change["quote_id"] in ct.quote_states(facts):
                    change = None
                    text = "ℹ️ Это предложение уже зарегистрировано. /partner_quotes"
                else:
                    text = ("🧾 Черновик цены сохранён. Это не договор и не разрешение платежа. "
                            "Для внутреннего одобрения: /partner_approve " + change["quote_id"])
            elif op == "quotes":
                quotes = ct.quote_states(facts)
                change = None
                if arg and (not arg.isascii() or not arg.isdecimal() or len(arg) > 8):
                    raise ValueError("partner_quotes_page_invalid")
                offset = max(0, int(arg or "1") - 1)
                rendered = [ct.format_quote(q) for q in reversed(tuple(quotes.values()))]
                lines = []
                for item in rendered[offset:]:
                    if len("\n".join(lines + [item])) > 3400:
                        break
                    lines.append(item)
                next_page = offset + len(lines) + 1
                visible_quotes = list(reversed(tuple(quotes.values())))[offset: offset + len(lines)]
                pending_ids = [q["quote_id"] for q in visible_quotes
                               if q["status"] == "pending_owner_approval"][:3]
                if pending_ids:
                    partner_markup = {"inline_keyboard": [
                        [{"text": "✅ Утвердить " + qid[3:11],
                          "callback_data": "cp:partner:approve:" + qid},
                         {"text": "❌ Отклонить " + qid[3:11],
                          "callback_data": "cp:partner:reject:" + qid}]
                        for qid in pending_ids
                    ] + partner_markup["inline_keyboard"]}
                text = ("🧾 Коммерческие предложения:\n"
                        + ("\n".join(lines) or "Пока нет. /partner_quote ID | копейки | RUB | условия")
                        + "\nЛимит одобрений: /setting partner_budget_limit_minor.rub = СУММА_В_КОПЕЙКАХ")
                if next_page <= len(rendered):
                    text += f"\nСледующая страница: /partner_quotes {next_page}"
            else:
                # Approval is for the exact immutable quote revision (quote_id).
                # Only the canonical owner action records the decision; callback
                # presentation never authorizes it. Enforce the internal budget
                # before accepting a new approval.
                budget_evidence = {}
                if op == "approve_quote":
                    current = ct.quote_states(facts).get(arg)
                    if current is None:
                        raise LookupError("partner_quote_not_found")
                    if current["status"] == "pending_owner_approval":
                        from application.business_flows import admin as admin_flows

                        settings = admin_flows.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1", business_id=business_id)).settings
                        budget_evidence = ct.budget_check(facts, settings, arg)
                change = ct.decision(facts, arg, approve=op == "approve_quote")
                if change and budget_evidence:
                    change = {**change, **budget_evidence,
                              "approved_by": user_id,
                              "quote_revision": arg}
                text = ("✅ Внутреннее согласование записано. Контрагенту не отправлено; "
                        "оплата и договор не оформлены." if op == "approve_quote"
                        else "🚫 Предложение отклонено.") if change else "ℹ️ Решение уже учтено."
            return done(text, change, partner_markup)
        except (ValueError, LookupError, PermissionError) as exc:
            return done(f"🤝 Не получилось: {exc}", None, partner_markup)



def handle_partners(payload, effects, env, *, event_store, send_tracked, flow_send, owner_view_scope, sales_ai_scope):
    """Owner partner search: add candidates, rank against goal terms (advisory, never contacts anyone)."""
    from html import escape


    body = require_mapping(payload or {})
    tenant_id = required_str(body, "tenant_id")
    op, arg = str(body.get("op") or "rank"), str(body.get("arg") or "").strip()
    active = active_businesses(event_store, tenant_id=tenant_id)
    scope = None
    if active:
        if op in {"join", "message_in", "stop"}:
            scope = partner_contact_scope(body, event_store, active, op, arg)
        else:
            scope = owner_view_scope(body, event_store, tenant_id, "business_manage")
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
    if op == "stats":
        return send_tracked(body, effects, env, text=pt.outreach_stats(facts), event_type=None, event_payload=None)
    if op == "email":
        from runtime.handler_impl.domains.public_event_ops import send_business_email

        ref = arg.partition("|")[0].strip()
        try:
            to, subject, text = pt.outreach_email(known.get(ref), pt.statuses(facts).get(ref, ""), arg, facts)
            sent, note = send_business_email(body, effects, env, event_store, to=to, subject=subject, text=text)
        except (ValueError, PermissionError) as exc:
            sent, note = False, f"🤝 Не получилось: {exc}"
        return send_tracked(body, effects, env, text=note, event_type="partners@v1" if sent else None, event_payload={
            "step": "partner_outreach_sent", "partner_id": ref, "channel": "email", "to": to, "subject": subject, "owner_approved": True} if sent else None)
    if op in {"invite", "join", "message_in", "stop", "send", "inbox"}:
        import secrets
        import time

        from application.business_flows import partners as dialogue

        user_id = required_str(body, "user_id")
        channel = str(body.get("channel") or "telegram").strip()
        reply = partial(flow_send, "partners@v1", body, effects, env)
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
        scope = sales_ai_scope(body, event_store, tenant_id)
        settings = sa.scoped_settings(flow_payloads(event_store, tenant_id=tenant_id,
            event_type="business_admin@v1"), scope) if scope is not None else {}
        return partner_ai_draft(arg, known, settings, body, effects, env,
            send=lambda text: send_tracked(body, effects, env, text=text,
                event_type=None, event_payload=None, reply_markup=partner_markup))
    if op in {"quote", "quotes", "approve_quote", "reject_quote"}:
        return partner_quote_flow(
            op, arg, facts, known, partner_markup, tenant_id=tenant_id,
            event_store=event_store, user_id=required_str(body, "user_id"), business_id=scope,
            done=lambda text, change, markup: send_tracked(
                body, effects, env, text=text, event_type="partners@v1" if change else None,
                event_payload=change, reply_markup=markup,
            ),
        )
    if op == "campaign":
        try:
            return _partner_campaign(arg, facts, known, body, effects, env, event_store=event_store, tenant_id=tenant_id, business_id=scope or "",
                                     send=partial(flow_send, "partners@v1", body, effects, env))
        except ValueError as exc:
            return send_tracked(body, effects, env, text=f"🤝 Не получилось: {exc}", event_type=None, event_payload=None)
    if op == "ref_result":
        if scope:
            return send_tracked(body, effects, env, text="Результат считается только по фактически подтверждённой записи.", event_type=None, event_payload=None, ok=False)
        text, ch = _partner_growth(pt, op, arg, tenant_id, known, facts)
        return send_tracked(body, effects, env, text=text, event_type="partners@v1" if ch else None, event_payload=ch)
    if op in {"status", "pitch", "ref"}:
        text, change = pt.partner_card(known, op, arg, tenant_id, facts, scope or "",
            flow_payloads(event_store, tenant_id=tenant_id, event_type="bookings@v1", business_id=scope) if scope and op == "ref" else ())
        if scope and op == "ref":
            text = partner_referral_link(text)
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
