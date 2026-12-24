"""Business admin sub-dispatch split out of business_flow_ops (catalog, ads, retention)."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from application.business_flows import ad_media as _ad_media
from application.business_flows import admin as ad
from application.business_flows import bookings as bk
from application.business_flows import catalog as cg
from application.business_flows import event_channels as ec
from application.business_flows import event_notifications as en
from application.business_flows import event_schedule_edit as ese
from application.business_flows import native_channels as nc
from application.business_flows import owner_panels as op_
from application.business_flows import projection
from application.business_flows import promotions as pm
from application.business_flows import sales as sl
from application.business_flows import sales_ai as sa
from application.organization.registry import OrganizationRegistry, active_businesses, business_organization
from runtime.messaging_policy_alert_subscriptions.settings_key import SETTING_KEY
from runtime.messaging_policy_alert_subscriptions.settings_value_builder import canonical_alert_subscriptions_value
from runtime.platform.config.env_flags import env_str

CATALOG_OPS = frozenset({
    "directions", "direction", "direction_add", "direction_edit", "direction_goal", "direction_archive", "direction_restore",
    "offerings", "offering_add", "offering_retire", "offering_restore", "offering_direction", "offering_rename", "offering_process",
    "offering_process_purge", "formats", "format_on", "format_off", "profile", "profile_set", "profile_details", "profile_confirm",
})
COMMERCE_OPS = frozenset({"commerce", "commerce_check", "commerce_expand"})


def _catalog(done, op, arg, facts_, now=None, *, tz, tz_write=None):
    """Directions / offerings / formats; archive keeps history (catalog.py). ``tz`` = business_timezone();
    with ``tz_write`` (P5-3 canonical) the profile timezone goes to its one owner (Organization) only."""

    c = cg.replay(facts_)
    if op == "offering_process":
        return done(cg.process_text(cg.offering_process(c, arg)))
    if op == "offering_process_purge":  # retention batch: one tracked fact per purged process, owner-triggered
        due = cg.process_purge_due(c, now_ms=int(now), limit=int(arg) if arg.isdigit() else 100)
        for fact in due[:-1]:
            done(f"🧹 Процесс очищен: {c.offerings[fact['offering_id']].title}", fact)
        if not due:
            return done("🧹 Нечего очищать: нет замороженных процессов старше срока хранения.")
        last = due[-1]
        return done(f"🧹 Процесс очищен: {c.offerings[last['offering_id']].title}. Всего: {len(due)}", last)
    if op == "directions":
        return done(cg.directions_text(c, archived=arg.strip().casefold() == "archived"))
    if op == "direction":
        return done(cg.direction_text(c, arg))
    if op == "offering_direction":
        ch = cg.bind_offering(c, arg)
        return done("🔗 Направление предложения обновлено. /offerings" if ch else "Уже так.", ch)
    if op == "direction_add":
        ch = cg.create_direction(c, arg)
        return done("✅ Направление создано. /directions" if ch else "Такое направление уже есть.", ch)
    if op == "direction_edit":
        return done("✏️ Направление обновлено.", cg.edit_direction(c, arg))
    if op == "direction_goal":
        return done("🎯 Цель сохранена.", cg.set_goal(c, arg))
    if op in {"direction_archive", "direction_restore"}:
        restore = op == "direction_restore"
        msg = "♻️ Направление восстановлено." if restore else "📦 Направление в архиве, данные сохранены."
        return done(msg, cg.archive(c, arg, restore=restore))
    if op == "offering_add":
        ch = cg.create_offering(c, arg)
        return done("✅ Предложение добавлено. /offerings" if ch else "Такое предложение уже есть.", ch)
    if op == "offering_rename":
        change = cg.rename_offering(c, arg)
        return done("Название изменено. /offerings" if change else "Без изменений.", change)
    if op == "offering_retire":
        return done("🗄 Убрано из активных; история сохранена.", cg.retire_offering(c, arg, now_ms=now))
    if op == "offering_restore":
        if not arg:
            rows = [f"{i}. {o.title}" for i, o in enumerate(cg.archived_offerings(c), 1)]
            return done("🗄 Архив предложений\n" + ("\n".join(rows) or "Пусто.") + "\nВернуть: /offering_restore N")
        return done("♻️ Предложение снова активно. /offerings", cg.restore_offering(c, arg))
    if op in {"format_on", "format_off"}:
        ch = cg.toggle_format(c, arg, enabled=op == "format_on")
        return done(("✅ Формат обновлён." if ch else "Уже так.") + "\n" + cg.formats_text(c), ch)
    if op == "formats":
        return done(cg.formats_text(c))
    if op == "profile_set":
        activity, _, new_tz = arg.partition("|")
        if tz_write is None or not new_tz.strip():
            return done("✅ Профиль обновлён.", cg.save_profile(c, arg if tz_write is None else activity))
        tz_write(new_tz.strip())  # validated by the Organization contract; no timezone in the profile fact
        return done(f"✅ Профиль обновлён. Часовой пояс: {new_tz.strip()}", cg.save_profile(c, activity) if activity.strip() else None)
    if op == "profile":
        return done(cg.profile_text(c, tz))
    if op == "profile_details":
        ch = cg.save_profile_details(c, arg)
        return done(cg.profile_review_text(cg.replay([*facts_, ch]) if ch else c), ch)
    if op == "profile_confirm":
        ch = cg.confirm_profile_details(c)
        return done("✅ Детали профиля подтверждены." if ch else "Уже подтверждено.", ch)
    return done(cg.offerings_text(c))


def program_screen(body, arg, *, event_store, actor, scope, decision_id):
    from application.business_flows.cockpit import markup
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
    from bootstrap.bootstrap_config_surface import build_bootstrap_config_surface
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore

    # Telegram and HTTP must contend on the same revision claim.
    claims = SQLiteIdempotencyStore(build_bootstrap_config_surface().api_idempotency_path)
    programs = ProgramPublicationRegistry(event_store=event_store, idempotency_store=claims)
    try:
        text, rows = cg.program_editor(programs, arg, tenant_id=body["tenant_id"], business_id=scope,
                                       actor=actor, decision_id=decision_id)
    except (ValueError, KeyError, RuntimeError):
        return "Проверьте поля и версию программы. Обновите список через /programs.", None
    return text, markup(rows)



CUSTOMER_PROGRAM_OPS = frozenset({"programs_list", "program_detail", "program_complete"})


def _program_completion_registry(*, event_store, idempotency_path):
    from pathlib import Path

    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
    from reliability.idempotency_store import JsonlIdempotencyStore

    return ProgramPublicationRegistry(event_store=event_store, idempotency_store=JsonlIdempotencyStore(
        Path(idempotency_path).with_name("program-completion-idempotency.jsonl")))


def _program_lesson_complete(body, env, *, event_store, idempotency_path, arg):
    """P3-44: canonical "lesson completed" after DecisionCore; the program registry is the only owner."""
    import json
    import time

    from config.env_flags import env_bool
    from runtime.handler_impl.core.payloads import required_str

    tenant_id, actor = required_str(body, "tenant_id"), required_str(body, "user_id")
    business_id = str(body.get("business_id") or "").strip()
    if not env_bool("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False):  # default OFF
        return {"ok": False, "status": "rejected", "reason": "program_lesson_completion_disabled"}
    if not business_id or not idempotency_path:
        return {"ok": False, "status": "rejected", "reason": "business_scope_required"}
    try:
        data = json.loads(arg)
        programs = _program_completion_registry(event_store=event_store, idempotency_path=idempotency_path)
        row = programs.record_lesson_completion(
            tenant_id=tenant_id, business_id=business_id, program_id=str(data["program_id"]),
            enrollment_id=str(data["enrollment_id"]), lesson_position=data["lesson_position"], attested_by=actor,
            decision_id=str(env.decision.decision_id), recorded_at_ms=int(time.time() * 1000))
    except (KeyError, TypeError, ValueError, RuntimeError) as exc:
        return {"ok": False, "status": "rejected", "reason": str(exc)[:120] or "program_lesson_completion_rejected"}
    return {"ok": True, "status": "ok", "completion": row}


def _creatives_text(arg):
    """/ad_creatives [bookings|won] ; variant:job:bps:leads:bookings:won ; ... -> one bounded advisory step."""
    from application.business_flows import yandex_growth as yg
    parts = [p.strip() for p in arg.split(";") if p.strip()]
    metric = parts.pop(0) if parts and parts[0] in yg.CREATIVE_METRICS else "bookings"
    keys = ("variant_id", "publication_job_id", "allocation_bps", "leads", "bookings", "won")
    arms = []
    for p in parts:
        v = [x.strip() for x in p.split(":")]
        if len(v) != 6:
            raise ValueError("формат: вариант:job:bps:лиды:записи:продажи")
        arms.append({k: (x if i < 2 else int(x)) for i, (k, x) in enumerate(zip(keys, v, strict=True))})
    r = yg.creative_allocation(arms, running=True, metric=metric)
    rows = [f"🎯 Креативы ({metric}): {r['status']}"]
    if r.get("winner_variant_id"):
        rows.append(f"Лидер: {r['winner_variant_id']}")
    if r.get("evidence"):
        rows.append("Предложение (рекомендация, бюджет не меняется): " + ", ".join(
            f"{e['variant_id']} {e['current_allocation_bps'] / 100:.0f}%→{e['proposed_allocation_bps'] / 100:.0f}%"
            for e in r["evidence"]))
    return "\n".join(rows)
def _retention(done, st, op, arg, now, *, tenant_id, event_store, business_id=None):
    """/retention cohorts and /reactivate -> sales lead; never sends (retention.py)."""
    from application.business_flows import bookings as bk
    from application.business_flows import retention as rt
    scope = str(business_id or "").strip()
    if not scope:
        return done("Выберите бизнес для просмотра клиентов.")
    def rows(kind):
        return projection.flow_rows(event_store, tenant_id=tenant_id, event_type=kind, business_id=scope)
    admin_rows = rows("business_admin@v1")
    settings = ad.replay([p for _, p in admin_rows]).settings
    days = int(settings.get("retention_days", "45")) if settings.get("retention_days", "45").isdigit() else 45
    slots = bk.replay(projection.flow_payloads(
        event_store, tenant_id=tenant_id, event_type="bookings@v1", business_id=scope,
    ))
    cands = rt.commercial_candidates(slots, admin_rows, rows("sales_pipeline@v1"), now_ms=now, inactive_days=days)
    if op == "retention":
        return done(rt.text(cands, st, inactive_days=days, tenant_id=tenant_id, business_id=scope))
    ch, cand = rt.prepare(st, cands, arg, tenant_id=tenant_id, business_id=scope)
    return done(
        f"🎯 Лид на возврат: {cand.customer_id}. Следующий шаг: {cand.next_action}. Сообщение не отправлено. Канал для связи не подтверждён."
        if ch
        else "ℹ️ Лид на этот цикл уже есть: /leads",
        ch,
    )


def _slot_with_offering(bk, arg, now, *, tenant_id, event_store, tz):
    """/add_slot in the business timezone (business_timezone()); ``#N`` binds the slot to catalog offering N."""

    c = cg.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"))
    change = bk.parse_slot(arg, now_ms=now, tz=tz)
    title, offering_id = cg.resolve_slot_title(c, change["title"])
    if offering_id:
        change = {**change, "title": title, "offering_id": offering_id}
        change["slot_id"] = bk.stable_id("slot", change["starts_at_ms"], title)
    return change

def _sales_inbound(done, body, env, *, tenant_id, event_store, effects):
    """Customer free text -> one lead_inbound fact (sales_intelligence); reply is the policy's text."""
    from application.business_flows import sales_inbound as si
    reply = str(body.get("reply") or "Спасибо, сообщение получено.")[:1000]
    scope = str(body.get("business_id") or "").strip() or None
    consent = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1") if scope or not active_businesses(event_store, tenant_id=tenant_id) else []
    account = str(body.get("provider_account_id") or "").strip() if scope else ""
    channel = str(body.get("channel") or "telegram").strip().lower()
    chat = str(body.get("chat_id") or "").strip()
    provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
    capture = sa.capture_context(consent, scope, provider)
    try:
        fact = si.record_message(
            projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1",
                          business_id=scope),
            channel=channel,
            subject=str(body.get("user_id") or ""),
            conversation_ref=chat or None,
            name=str(body.get("name") or ""),
            source_ref=f"{channel}-bot:{account}" if account else "managed_bot",
            provider_account_id=account or None,
            event_id=str(getattr(env.decision, "correlation_id", "") or getattr(env.decision, "decision_id", "")),
            text=body.get("arg"),
            ai_allowed=bool(capture),
        )
    except ValueError:
        fact = None
    if capture and fact:
        fact["ai_capture_context"] = capture
    if channel in {"vk", "max"} and scope:
        if not fact or not account:
            return {"ok": True}
        user_id = str(body.get("user_id") or "")
        return effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
            user_id=user_id, event_type="sales_pipeline@v1",
            payload={**fact, "tenant_id": tenant_id, "business_id": scope, "user_id": user_id})
    return done(reply, fact)

PROMO_OPS = frozenset({"promote", "promotions", "promo_open", "promo_book"})

def _destination(camp, *, tenant_id, event_store):
    """Acquisition destination for a campaign over the replayed bot + native channel connections."""
    from application.business_flows import bot_provisioning as botprov

    bots = list(botprov.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="bot_provisioning@v1")).values())
    conns = nc.messenger_connections(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"))
    return pm.acquisition_destination(camp, base_url=env_str("PUBLIC_BASE_URL", ""), bots=bots, connections=conns)


def _promotions(done, bk, op, arg, now, slots, facts, *, user_id, tenant_id, event_store, tz):
    """Slot promotions (donor ``promotions``): owner creates/refreshes, customer opens/books with attribution."""
    import secrets

    camps = pm.replay(facts)
    c = cg.replay(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"))

    def line(slot_id: str) -> str:
        return bk.fmt(slots[slot_id], tz) if slot_id in slots else "слот удалён"

    if op == "promotions":
        return done(pm.stats_text(camps, line), None)
    if op == "promote":
        n, _, channel = arg.partition(" ")
        opens = bk.upcoming(slots, now_ms=now, status="open")
        if not n.isdigit() and opens:  # donor prepare_nearest_acquisition_destination: no N -> nearest open slot
            n, channel = str(opens.index(pm.nearest_open_slot(opens)) + 1), arg.strip()
        if not n.isdigit() or not 0 < int(n) <= len(opens):
            raise ValueError("/promote [N] [канал] — N из /slots; без N — ближайшее свободное время")
        slot = opens[int(n) - 1]
        oid = next((f.get("offering_id") for f in facts
                    if f.get("step") == "slot_opened" and f.get("slot_id") == slot.slot_id), None)
        off = c.offerings.get(str(oid or ""))
        brief = pm.Brief(c.activity[:80], c.activity, off.title if off else slot.title,
                         off.description if off else "", bk.fmt(slot, tz), slot.duration_min)
        ch = pm.save(camps, slot_id=slot.slot_id, channel=channel or "telegram", brief=brief, new_token=secrets.token_urlsafe(12))
        camp = pm.replay([ch])[ch["promotion_id"]]
        links = pm.destination_lines(_destination(camp, tenant_id=tenant_id, event_store=event_store))
        return done(
            f"📣 Кампания [{camp.channel}] готова. Ссылка: /start {pm.PREFIX}{camp.token}\n"
            + "".join(x + "\n" for x in links)
            + "\n"
            + pm.card(camp, line(slot.slot_id)),
            ch,
        )
    token = pm.parse_start_payload(arg) or arg
    camp = pm.by_token(camps, token)
    slot = slots.get(camp.slot_id)
    if op == "promo_open":
        return done(pm.card(camp, line(camp.slot_id)), pm.opened_fact(camp, user_id))
    if slot is None or slot.status != "open" or slot.starts_at_ms <= now:
        raise ValueError("это время уже недоступно, смотрите /slots")
    ch = {
        **bk.book(slots, slot, customer_id=user_id, now_ms=now),
        "promotion_id": camp.campaign_id,
        "source_token": camp.token,
    }
    return done(f"✅ Вы записаны: {line(slot.slot_id)}", ch)


EVENT_OPS = frozenset({"add_sessions", "edit_slot", "event_schedule", "reschedule_slot", "schedule"})


def _events(done, push, bk, op, arg, now, slots, *, tz):
    """Owner event editing over sessions (donor events + event_notifications reschedule)."""

    live = [s for s in bk.upcoming(slots, now_ms=now) if s.status != "closed"]
    if op == "schedule":
        rows = "\n".join(f"{i}. {bk.fmt(s, tz)} · {'занят' if s.status == 'booked' else 'свободен'}" for i, s in enumerate(live, 1))
        return done("🗓 Расписание\n\n" + (rows or "Пока пусто.") + "\n\n/edit_slot N [мин] [название] · /reschedule_slot N ГГГГ-ММ-ДД ЧЧ:ММ · /event_schedule N — вся серия")
    if op == "add_sessions":
        sessions = bk.parse_sessions(arg, now_ms=now, tz=tz)
        rows = "\n".join(bk.fmt(s, tz) for s in bk.replay(sessions).values())
        return done(f"📅 Сессии открыты ({len(sessions)}):\n{rows}", {"step": "sessions_opened", "sessions": sessions})
    n, rest = ([*arg.split(None, 1), "", ""])[:2]
    slot = live[int(n) - 1] if n.isdigit() and 0 < int(n) <= len(live) else None
    if op == "event_schedule":
        if slot is None:
            raise ValueError("slot_not_found: /event_schedule N")
        series = op_.series_of(slot, slots)
        if not rest.strip():
            return done(ese.edit_message(series, tz=tz) + f"\n\nОтвет: /event_schedule {n} и строки ниже", None)
        text, ch, moved = ese.edit_result(series, rest, now_ms=now, tz=tz, slots=slots)
        return done(text, ch, moved=moved, push=push, tz=tz)
    if op == "edit_slot":
        ch = bk.edit(slot, rest, slots=slots)
        updated = replace(slot, title=ch["title"] or slot.title, duration_min=ch["duration_min"] or slot.duration_min, revision=ch["revision"])
        return done("✏️ Обновлено: " + bk.fmt(updated, tz), ch, moved=[(slot, updated)], push=push, tz=tz)
    ch = bk.reschedule(slot, rest, now_ms=now, tz=tz, slots=slots)
    moved = replace(slot, starts_at_ms=ch["starts_at_ms"], revision=ch["revision"])
    return done(f"🔁 Перенесено: {bk.fmt(moved, tz)}\nНапоминания пересчитаны (ревизия {ch['revision']}).", ch, moved=[(slot, moved)], push=push, tz=tz)


CHANNEL_OPS = frozenset({"link_channels", "channel_verify"})


def _event_channels(done, bk, op, arg, now, slots, facts, *, user_id, platform="telegram", tz):
    """Booking messenger verification (donor event_registration_channels)."""

    if op == "channel_verify":
        ch = ec.consume(
            facts, slots, token=ec.extract_token(arg) or "", platform=platform, external_subject=user_id, now_ms=now
        )
        slot = slots[ch["slot_id"]]
        extra = "\nСогласие на рекламные сообщения записано." if ch["marketing_consent"] else ""
        return done(
            f"✅ {platform}: аккаунт подтверждён для записи {bk.fmt(slot, tz)}.\nНапоминания придут сюда.{extra}", ch
        )
    n, _, rest = arg.partition(" ")
    mine = bk.upcoming(slots, now_ms=now, customer_id=user_id)
    slot = mine[int(n) - 1] if n.isdigit() and 0 < int(n) <= len(mine) else None
    tokens, ch = ec.issue(slot, customer_id=user_id, marketing=rest.replace(",", " ").split(), now_ms=now)
    rows = "\n".join(f"{p}: /start {ec.PREFIX}{t}" for p, t in tokens.items())
    return done(f"🔗 Ссылки подтверждения (действуют 1 час, одноразовые):\n{rows}", ch)


PANEL_OPS = frozenset({"announce", "event_promo", "attention", "ad_channels", "ad_channel", "setup_channel", "journey"})


def _owner_journey(bk, slots, *, tenant_id, event_store, business_id="", now):
    from application.business_flows import event_series as es
    from application.business_flows.retention import confirmed_return_customers

    def rows(t):
        return projection.flow_rows(event_store, tenant_id=tenant_id, event_type=t, business_id=business_id or None)

    sales, series, booking = (rows(t) for t in ("sales_pipeline@v1", "event_series@v1", "bookings@v1"))
    return op_.journey_text(
        leads=len(sl.replay([p for _, p in sales]).leads), slots=slots,
        attendance=es.replay([p for _, p in series]).attendance,
        payments=list(ad.replay([p for _, p in rows("business_admin@v1")]).payments.values()),
        camps=pm.replay([p for _, p in booking]),
        reactivated=len(confirmed_return_customers(sales, booking, series, now_ms=now)),
    )


def _panels(done, *a, **kw):
    """Owner read-only panels (owner_panels.py); never sends to customers, never spends."""
    try:
        return _panel(done, *a, **kw)
    except ValueError as exc:
        return done(f"📊 Не получилось: {exc}", None)


def _panel(done, bk, op, arg, now, slots, facts, *, tenant_id, event_store, business_id="", tz):
    from runtime.ads.connector_wiring import ad_connections_enabled, yandex_direct_configured

    ready = ad_connections_enabled() and yandex_direct_configured()
    if op == "ad_channels":
        return done(op_.ad_channels_text(yandex_ready=ready), None)
    if op == "ad_channel":
        return done(op_.ad_channel_text(op_.ad_channel(arg, yandex_ready=ready)), None)
    if op == "setup_channel":
        return done(op_.setup_text(arg), None)
    if op == "attention":
        due = bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts))
        return done(op_.attention_text(*op_.attention(due, now_ms=now)), None)
    if op == "journey":
        return done(_owner_journey(bk, slots, tenant_id=tenant_id, event_store=event_store, business_id=business_id, now=now).lstrip(), None)
    live = [s for s in bk.upcoming(slots, now_ms=now) if s.status != "closed"]
    n, _, rest = arg.partition(" ")
    if not (n.isdigit() and 0 < int(n) <= len(live)):
        raise ValueError("укажите номер из /schedule")
    slot, camps = live[int(n) - 1], pm.replay(facts)
    if op == "announce":
        return done(op_.announcement(slot, slots, camps, description=rest, tz=tz), None)
    return done(op_.promotion_text(op_.promotion_snapshot(slot, slots, camps)), None)


XP_OPS = frozenset(
    {"xp_list", "xp_add", "xp_activate", "xp_bind", "xp_disable", "xp_feedback", "xp_value", "xp_ingest",
     "xp_uiii_config", "xp_uiii_status", "xp_uiii_key_add", "xp_uiii_key_revoke", "xp_uiii_allow", "xp_uiii_deny"}
)


def booking_choice(op, arg, open_slots, mine, *, ref, menu, done, tz):
    pick = {"book": open_slots, "cancel": mine}.get(op, [])
    chosen = pick[int(arg)-1] if arg.isascii() and arg.isdigit() and len(arg) <= 9 and 0 < int(arg) <= len(pick) else None
    if op not in {"book", "cancel"} or not arg.startswith(("pick:", "preview:")):
        return chosen, None
    mode, _, token = arg.partition(":")
    matches = [slot for slot in pick if ref(slot, operation=op) == token]
    if len(matches) != 1:
        return None, done("Эта запись устарела. Откройте актуальное расписание.", markup=menu)
    if mode == "preview" and op == "cancel":
        from application.business_flows.cockpit import markup
        return None, done("Подтвердите отмену: " + bk.fmt(matches[0], tz),
                          markup=markup([[("Да, отменить", "bk:confirm:" + token)], [("Не отменять", "bk:mine:0")]]))
    return (matches[0], None) if mode == "pick" else (None, done("Эта кнопка устарела.", markup=menu))


def booking_page(rows, page: int, *, mine: bool, tz: str, ref) -> tuple[str, dict]:
    from application.business_flows.cockpit import markup

    size = 6
    pages = max(1, (len(rows) + size - 1) // size)
    if not 0 <= page < pages:
        route = "mine" if mine else "list"
        return "Эта страница устарела. Откройте актуальный список.", markup([
            [("Открыть список", f"bk:{route}:0")], [("🏠 Кабинет", "bk:home")]])
    start = page * size
    window = rows[start:start+size]
    verb = "cancel" if mine else "book"
    title = "🗓 Мои записи" if mine else "📅 Свободные слоты (записаться: /book N)"
    lines = [f"{i}. {bk.fmt(slot, tz)}" for i, slot in enumerate(window, start + 1)]
    buttons = [[(f"{i}. {'Отменить' if mine else 'Записаться'} · {slot.title}"[:40],
                  f"bk:{verb}:{ref(slot, operation=verb)}")] for i, slot in enumerate(window, start + 1)]
    route = "mine" if mine else "list"
    nav = [(label, f"bk:{route}:{target}") for label, target in (("⬅️ Назад", page-1), ("Далее ➡️", page+1)) if 0 <= target < pages]
    cmd = "/my_bookings" if mine else "/slots"
    fallback = " · ".join(f"{cmd} page:{target}" for target in (page-1, page+1) if 0 <= target < pages)
    text = title + "\n\n" + ("\n".join(lines) or "Пока пусто.") + f"\nСтраница {page+1}/{pages}"
    if fallback:
        text += "\n" + fallback
    return text, markup(buttons + ([nav] if nav else []) + [[("🏠 Кабинет", "bk:home")]])



def booking_reply(send, body, effects, env, event_store, text, change=None, markup=None, *, moved=(), push=None, tz=None):
    """Persist booking/schedule before acknowledging or notifying participants."""
    step = (change or {}).get("step")
    if change and (step in {"booked", "booking_cancelled", "slot_edited", "slot_rescheduled", "series_rescheduled"} or body.get("_booking_native") and step != "reminder_sent"):
        tenant, user, business = body["tenant_id"], body["user_id"], str(body.get("business_id") or "")
        if not (effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                user_id=user, event_type="bookings@v1", payload={**change, "tenant_id": tenant, "user_id": user, **({"business_id": business} if business else {})}) or {}).get("ok"):
            return {"ok": False, "reason": "booking_change_not_recorded"}
        latest = bk.replay(projection.bookings_facts(projection.flow_payloads(event_store, tenant_id=tenant, event_type="bookings@v1"), business_id=business, strict_scope=bool(change.get("partner_id"))))
        if step in {"booked", "booking_cancelled"}:
            slot = latest.get(change["slot_id"])
            expected = (change["customer_id"], "booked") if step == "booked" else ("", "open")
            if not slot or (slot.customer_id, slot.status, slot.revision) != (*expected, change["revision"]):
                from core.ux.unified_messenger_menu import customer_booking_menu
                return send("📅 Запись изменилась. Откройте актуальное расписание.", markup=customer_booking_menu())
            if body.get("_booking_native"):
                body["_booking_notice"] = {key: change[key] for key in ("step", "slot_id", "customer_id", "revision")}
        elif step in {"slot_edited", "slot_rescheduled", "series_rescheduled"}:
            if any(latest.get(new.slot_id) != new for _, new in moved) or (step == "slot_edited" and not bk.edit_readback_matches(latest, change)):
                return send("📅 Расписание изменилось. Откройте актуальный список; уведомления не отправлены.")
            recipients = [(old, new) for old, new in moved if old.status == "booked" and old.customer_id]
            accepted = sum(bool((push(en.schedule_change_text(old, new, tz), old.customer_id,
                notice=dict(step="slot_rescheduled" if old.starts_at_ms != new.starts_at_ms else "slot_edited", slot_id=new.slot_id, customer_id=old.customer_id, revision=new.revision)) or {}).get("ok")) for old, new in recipients)
            text += f"\nУведомления подтверждены провайдером: {accepted} из {len(recipients)}." if recipients else ""
        change = None
    return send(text, change, markup)


def reconcile_native_reminders(body, effects, env, slots, facts, now, customer_id):
    """Project actual provider acceptance from the existing scoped queue history, never resend."""
    from runtime.business_autonomy.provider_sync_history import ProviderSyncHistory
    tenant, business = body["tenant_id"], str(body.get("business_id") or "")
    if not business or not projection.bookings_business_scope_required():
        return facts
    grouped = {}
    recovered = []
    for slot, minutes, _ in bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts)):
        route = bk.booking_native_route(slot.customer_id)
        if not route or (customer_id is not None and slot.customer_id != customer_id):
            continue
        channel, account, recipient = route
        provider = channel + "_messaging"
        context = dict(slot_id=slot.slot_id, customer_id=slot.customer_id, revision=slot.revision, minutes=minutes, recipient=recipient)
        job_id = f"provider-sync-{provider}-{bk.booking_message_identity(tenant, business, provider, account, context)[:32]}"
        grouped.setdefault(provider, {})[job_id] = context
    history = ProviderSyncHistory() if grouped else None
    for provider, pending in grouped.items():
        rows = history.find_for_queue_jobs(tenant_id=tenant, business_id=business, provider_key=provider, queue_job_ids=tuple(pending))
        for job_id, context in pending.items():
            row = rows.get(job_id, {})
            parsed = row.get("parsed_response")
            ref = str(parsed.get("resource_id") or "").strip() if isinstance(parsed, dict) else ""
            if not (row.get("queue_job_id") == job_id and row.get("tenant_id") == tenant and row.get("business_id") == business
                    and row.get("provider_key") == provider and row.get("operation") == "message_send" and row.get("mode") == "live"
                    and row.get("status") == "live_executed" and row.get("accepted") is True and ref and ref != job_id):
                continue
            fact = {**context, "step": "reminder_sent", "tenant_id": tenant, "business_id": business,
                    "provider_receipt_ref": ref, "receipt_state": "provider_accepted"}
            if (effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                user_id=context["recipient"], event_type="bookings@v1", payload=fact) or {}).get("ok"):
                recovered.append(fact)
    return facts + recovered


def dispatch_booking_reminders(participant_send, send, body, effects, env, bk, slots, facts, now, tz):
    """Push every due 24h/3h/15m reminder to its participant; each delivery records its own idempotent fact."""
    due = bk.due_reminders(slots, now_ms=now, sent=bk.sent_reminders(facts))
    delivered = 0
    for slot, minutes, label in due:
        rtext = channel_reminder_copies(effects, env, body, facts, bk, slot, minutes, label, tz)
        out = participant_send(rtext, slot.customer_id, event_type="bookings@v1", event_payload={
            "step": "reminder_sent", "slot_id": slot.slot_id, "customer_id": slot.customer_id, "minutes": minutes, "revision": slot.revision, "push": True})
        delivered += bool((out or {}).get("ok", False))
    text = f"⏰ Напоминаний отправлено: {delivered} из {len(due)}."
    return send(text=text, event_type=None, event_payload=None)


def channel_reminder_copies(effects, env, body, facts, bk, slot, minutes, label, tz) -> str:
    """Mirror a due reminder to the participant's verified VK/MAX identities via the existing
    native provider queue; returns the reminder text (channel vk/max -> _NativeProviderQueueAdapter; MAX paced by ProviderPacingCoordinator)."""
    import hashlib

    text = f"⏰ Напоминание ({label}): {bk.fmt(slot, tz)}\n" + en.reminder_text(slot, minutes, tz=tz)
    tenant_id = str(body.get("tenant_id") or "")
    business_id = str(body.get("business_id") or tenant_id)
    for (sid, cid, plat), subject in sorted(ec.channels(facts).items()):
        if sid != slot.slot_id or cid != slot.customer_id or plat not in ("vk", "max") or subject == slot.customer_id or (bk.booking_native_route(cid) and not projection.bookings_business_scope_required()):
            continue
        route = bk.booking_native_route(subject)
        if (route and (route[0] != plat or not (body.get("business_id") and projection.bookings_business_scope_required()))) or (not route and subject.count(":") >= 2):
            continue
        subject = route[2] if route else (subject.split(":", 1)[1] if subject.startswith(plat + ":") else subject)
        native = {"provider_key": f"{plat}_messaging", "business_id": business_id,
                  **({"provider_account_id": route[1]} if route else {}), **({"chat_id": ""} if plat == "max" else {})}
        if plat == "vk":
            seed = f"{tenant_id}:{business_id}:{slot.slot_id}:{slot.revision}:{minutes}:{native.get('provider_account_id','')}:{subject}".encode()
            native.update(peer_id=subject, random_id=(int(hashlib.sha256(seed).hexdigest()[:8], 16) & 0x7fffffff) or 1)
        effects.send_message(
            decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
            business_id=business_id, user_id=subject, text=text, channel=plat,
            track_payload={"_provider_native": native, "_provider_booking_reminder": {"slot_id": slot.slot_id, "customer_id": slot.customer_id, "minutes": minutes, "revision": slot.revision}},
        )  # fmt: skip
    return text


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


def partner_referral_landing(body, effects, env, store, op, arg, now, *, send):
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
    """Partner campaigns (discovery provider not connected: preparation only) and confirmed referral results."""

    try:
        if op == "campaign":  # Название | N
            name, _, n = arg.partition("|")
            ch = pt.start_campaign(name, int(n.strip() or 50), today=datetime.now(UTC).date().isoformat())
            return (f"🤝 Кампания «{ch['name']}» (цель {ch['target_count']}) сохранена. Поиск партнёров "
                    "не подключён: добавляйте кандидатов /partner_add — никому ничего не отправляется."), ch
        tok, _, key = arg.partition(" ")  # ref_TOKEN ключ_результата
        ch = pt.record_referral_result(known, facts, tenant_id, tok, key)
        return ("✅ Результат партнёра учтён." if ch else "ℹ️ Этот результат уже учтён."), ch
    except (ValueError, LookupError) as exc:
        return f"🤝 Не получилось: {exc}", None


def _trials(op, arg, facts):
    """Creative A/B trials (donor /experiments): owner-entered metrics, CAS winner apply; never touches ads."""
    import time

    from application.business_flows import creative_trials as ct
    from application.business_flows import creative_winner as cw

    trials, now = ct.replay(facts), int(time.time() * 1000)
    try:
        if op == "ad_trial":
            ch = ct.record(arg, now_ms=now)
            return (f"🧪 Тест креативов {ch['trial_id'][:8]} сохранён. /ad_trial_view {ch['trial_id'][:8]}",
                    None if ch["trial_id"] in trials else ch)
        if op == "ad_trials":
            rows, more = ct.list_page(trials, role="owner", offset=int(arg) if arg.isdigit() else 0)
            lines = [f"• {t['trial_id'][:8]} {t['date_from']}…{t['date_to']} r{t['revision']}" for t in rows]
            return "🧪 Тесты креативов\n" + ("\n".join(lines) or "Пока нет: /ad_trial") + ("\n…ещё" if more else ""), None
        ref, _, fp = arg.partition(" ")
        trial = trials[ct.resolve_reference(trials, role="owner", reference=ref)]
        if op == "ad_trial_view":
            pv = cw.preview(trial)
            rec = pv["recommendation"]
            tail = f"\nПрименить: /ad_trial_apply {ref} {pv['fingerprint']}" if rec["status"] == "ready" else ""
            return f"🧪 {ref}: {rec['status']} {rec.get('winner_variant_id') or ''}".rstrip() + tail, None
        plan = cw.apply(trial, expected_revision=int(trial["revision"]), expected_fingerprint=fp.strip(), confirmed=True)
        return f"✅ Победитель {plan['winner_variant_id']} применён (ревизия {plan['revision']}).", ct.applied(plan, trial, now_ms=now)
    except (ValueError, PermissionError, cw.CreativeWinnerApplyError) as exc:
        return f"🧪 Не получилось: {exc}", None


def _revenue_text(op, arg, now, timed):
    """Owner read-only attribution/outcome screens, using the authenticated business scope."""

    adm, bkg = timed("business_admin@v1"), timed("bookings@v1")
    win = {"occurred_from": now - 30 * 86_400_000, "occurred_to": now + 1}
    if op == "outcomes":
        rows = pm.outcomes(adm, bkg, outcome_type=arg if arg in ("payment", "refund", "booking") else "", limit=15)
        lines = [f"• {r['type']} {pm.money_minor(r['amount_minor'], r['currency']) if r['currency'] else ''}"
                 f" клиент {r['customer_id'] or '—'}" for r in rows]
        return "📒 Итоги (последние)\n\n" + ("\n".join(lines) or "Пока нет.")
    if op == "trace":
        if not arg:
            return "Формат: /attribution id_клиента"
        t = pm.customer_trace(bkg, arg)
        return (f"🧭 Первый контакт клиента {arg}: кампания {t['campaign_id']} [{t['channel']}] ({t['kind']})"
                if t else f"🧭 У клиента {arg} нет атрибутированного контакта.")
    if op == "economics":
        e = pm.unit_economics(adm, bkg, **win)
        ch = "\n".join(f"  {k}: {pm.money_minor(v, e['currency'])}" for k, v in e["revenue_by_channel_minor"].items())
        return (f"📈 Экономика за 30 дней\nЧистая выручка: {pm.money_minor(e['net_minor'], e['currency'])}\n"
                f"Платящих клиентов: {e['paying_customers']}\nПо каналам:\n{ch or '  —'}\n"
                "ROAS/CAC не считаются: расход не подтверждён рекламным кабинетом.")
    j = pm.revenue_journey(adm, bkg, **win)
    return (f"🛤 Путь клиента за 30 дней\nКонтакт: {j['touched']} → запись: {j['booked']} → оплата: {j['paid']}\n"
            f"Из контакта в оплату: {j['touched_then_paid']}")


def _visual(body, effects, env, facts, arg, done, *, now_ms: int = 0, event_store=None):
    """/visual Название [| стиль [| формат]] or /visual Название | style x: YandexART via executor."""
    from application.business_flows import event_landing as el
    from application.business_flows import visual_creatives as vc

    title, cmd, val = vc.parse_command(arg)
    st = vc.replay(facts("event_series@v1"))
    key = vc.key_for(title)
    if cmd == "style" and val == "clear":
        cleared, fs = vc.clear_style(title, st)
        return done("🎨 Стиль сброшен: снова «фото»." if cleared else "ℹ️ Свой стиль не был задан.", *fs[:1])
    if cmd == "style":
        return done(f"🎨 Стиль «{vc.STYLE_LABELS.get(val, val)}» запомнен.", vc.save_style(title, val))
    style = cmd if cmd in vc.STYLES else st.styles.get(key, "photo")
    fmt = cmd if cmd in vc.FORMATS else (val or "post")
    ld = el.replay(facts("event_series@v1")).get(el.key_for(title))
    brief = vc.build_brief(title, context=(ld.sections.get("about", "") if ld else ""), style=style, fmt=fmt)
    knobs = _ad_media.media_gen_operator_env(env_str)
    if _ad_media.media_gen_enabled(knobs):
        text, fact = _ad_media.generate_budgeted(
            facts=facts("event_series@v1"), brief=brief, env=knobs,
            now_ms=now_ms, event_store=event_store, tenant_id=str(body.get("tenant_id") or ""),
            call=lambda adapter: adapter(effects, env, body, brief),
        )
        return done(text, fact)
    if brief.payload_key in st.generated:
        g = st.generated[brief.payload_key]
        return done(f"🖼 Такое изображение уже создано: {g['path']} ({g['size']} байт). Повтор не тратит бюджет.")
    folder = env_str("YANDEX_ART_FOLDER_ID", env_str("YANDEXGPT_FOLDER_ID", env_str("YANDEX_FOLDER_ID", ""))).strip()
    gen = getattr(effects, "marketing_image_generate", None)
    if not folder or gen is None:
        return done("🔒 Изображения доступны только через YandexART (нужен YANDEX_ART_FOLDER_ID и ключ).")
    dec = env.decision
    out = gen(
        decision_id=str(dec.decision_id),
        correlation_id=str(dec.correlation_id),
        admin_id=str(body.get("user_id") or "owner"),
        brief=brief.to_mapping(),
        payload_key=brief.payload_key,
    )
    if not (isinstance(out, dict) and out.get("ok")):
        return done("⚠️ YandexART сейчас недоступен, попробуйте позже.")
    fact = vc.generated_fact(brief, path=str(out.get("path") or ""), size=int(out.get("size") or 0))
    label = f"{vc.STYLE_LABELS[brief.style]}, {brief.width_ratio}:{brief.height_ratio}"
    return done(f"🖼 Изображение готово ({label}): {fact['path']}", fact)


def _yandexart_media_adapter(effects, env, body, brief):
    folder = env_str("YANDEX_ART_FOLDER_ID", env_str("YANDEXGPT_FOLDER_ID",
                     env_str("YANDEX_FOLDER_ID", ""))).strip()
    generator = getattr(effects, "marketing_image_generate", None)
    if not folder or not callable(generator):
        return {"ok": False}
    return generator(
        decision_id=str(env.decision.decision_id),
        correlation_id=str(env.decision.correlation_id),
        admin_id=str(body.get("user_id") or ""),
        brief=brief.to_mapping(), payload_key=brief.payload_key,
    )


_ad_media.register_media_provider("yandexart", _yandexart_media_adapter)


def _visual_publish(body, facts, arg, done):
    """Separate explicit owner confirmation, never a side effect of generation."""
    from application.business_flows import event_series as es
    from application.business_flows import visual_creatives as vc

    if not _ad_media.media_gen_enabled(_ad_media.media_gen_operator_env(env_str)):
        return done("🔒 Публикация сгенерированных изображений выключена оператором.")
    try:
        key, event_id, stage, slot, confirmed = _ad_media.parse_media_publish(arg)
    except ValueError as exc:
        return done(str(exc))
    generated = vc.replay(facts("event_series@v1")).generated.get(key)
    if not generated:
        return done("Изображение с этим ключом не найдено. Создайте его через /visual.")
    if not confirmed:
        return done(f"Предпросмотр: {generated['path']} → {event_id} / {stage} / {slot}.\n"
                    f"Для подтверждения: /visual_publish {key} | {event_id} | {stage} | {slot} | да")
    state = es.replay(es.expand(facts("event_series@v1")))
    try:
        asset, events = es.store_generated_asset(
            state, event_id=event_id, stage=stage, slot_key=slot, kind="image",
            stored_reference=str(generated["path"]), source_ref=key,
        )
    except (ValueError, RuntimeError) as exc:
        return done(f"⚠️ Не удалось привязать изображение: {type(exc).__name__}")
    change = events[0] if len(events) == 1 else (
        {"step": "batch", "facts": events} if events else None
    )
    return done(f"✅ Изображение привязано к событию, ревизия {asset['revision']}.", change)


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


def _sales_ai(send, body, effects, st, arg, *, decision, tenant_id, event_store, lead_idempotency_path=None, authorized):
    from application.business_flows.sales_ai_execution import draft_reply
    return draft_reply(send, body, effects, st, arg, decision=decision, tenant_id=tenant_id,
                       event_store=event_store, idempotency_path=lead_idempotency_path, authorized=authorized)


def _commerce(done, body, st, op, arg, *, tenant_id, event_store):
    """Tariff usage/limits (ai_commerce port): usage from team roles + bookings customers; no private ledger."""

    usage = ad.commerce_usage(event_store, tenant_id, str(body.get("user_id") or ""), st.archived_customers)
    if op == "commerce_check":
        sku, _, units = arg.partition(" ")
        if not units.strip().isdigit():
            raise ValueError("формат: /commerce_check staff_seat|active_customer N")
        lim = ad.allowances(st)
        p = ad.commerce_proposal(
            operation_id=f"owner-check:{sku}:{units.strip()}", tenant_id=tenant_id, sku=sku.strip(),
            requested_units=int(units), used=usage.get(sku.strip(), 0), allowance=lim.get(sku.strip(), 0),
        )
        verdict = "нужен больший тариф" if p["kind"] == "upgrade" else "входит в тариф"
        return done(f"🧮 {ad.SKU_LABELS[p['sku']]} +{p['requested_units']}: {p['projected_total']}/{p['allowance']} — {verdict}")
    overview = ad.commerce_overview(st, tenant_id=tenant_id, usage=usage)
    if op == "commerce_expand":
        facts_ = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
        ch = ad.expansion_request(overview, tenant_id=tenant_id, known=ad.requested_cases(facts_))
        if ch is None:
            return done("📨 Запрос на расширение уже зарегистрирован; оператор свяжется в боте.")
        return done("📨 Запрос на расширение тарифа зарегистрирован (обращение billing).\n" + ch["title"], ch)
    return done(ad.commerce_text(overview))


def _organization_settings(*, event_store, idempotency_path, body, tenant_id, op, arg, decision_id):
    """Use the existing organization registry, not a second Telegram-owned store."""
    from pathlib import Path

    from reliability.idempotency_store import JsonlIdempotencyStore

    if not idempotency_path or not str(body.get("business_id") or "").strip():
        return "🏢 Выберите бизнес; реестр недоступен без подтверждённого контекста.", None
    try:
        registry = OrganizationRegistry(
            event_store=event_store,
            idempotency_store=JsonlIdempotencyStore(Path(idempotency_path)),
        )
        return organization_card(
            registry=registry, tenant_id=tenant_id,
            business_id=str(body["business_id"]),
            user_id=str(body["user_id"]), operation=op,
            arg=arg, decision_id=decision_id,
        )
    except (RuntimeError, ValueError, LookupError, OSError):
        return ("🏢 Не удалось открыть или сохранить карточку. Проверьте формат команды и доступ к реестру.",
                {"inline_keyboard": [[{"text": "⬅️ Настройки", "callback_data": "settings:menu"}]]})


def organization_card(*, registry: OrganizationRegistry, tenant_id: str, business_id: str,
                      user_id: str, operation: str, arg: str, decision_id: str) -> tuple[str, dict]:
    if operation not in {"organization_show", "organization_create", "organization_name", "organization_type"}:
        raise ValueError("unsupported_organization_operation")
    preferred = business_organization(registry, tenant_id=tenant_id, business_id=business_id)
    if operation != "organization_show" and not arg:
        raise ValueError("organization_value_required")
    identity = {"tenant_id": tenant_id, "business_id": business_id}
    audit = {"actor_id": user_id, "decision_id": decision_id}
    if operation == "organization_create":
        if preferred is not None:
            raise ValueError("organization_already_exists")
        name, divider, kind = arg.partition("|")
        if not name.strip():
            raise ValueError("organization_name_required")
        preferred = registry.create(
            **identity, organization_id=business_id, idempotency_key=decision_id,
            name=name.strip(), organization_type=kind.strip() if divider else None,
            event_metadata=audit,
        )
    elif operation in {"organization_name", "organization_type"}:
        if preferred is None:
            raise ValueError("organization_not_created")
        field = "name" if operation == "organization_name" else "organization_type"
        if getattr(preferred, field) != arg.strip():
            preferred = registry.update(
                **identity, organization_id=preferred.organization_id,
                idempotency_key=decision_id, event_metadata=audit, **{field: arg.strip()},
            )
    if preferred is None:
        text = ("🏢 Организация\n\nКарточка ещё не создана.\n"
                "Создать: /org_create Название организации | тип")
    else:
        preferred = registry.get(**identity, organization_id=preferred.organization_id)
        text = (f"🏢 Организация\n\nНазвание: {preferred.name or 'не указано'}\n"
                f"Тип: {preferred.organization_type or 'не указан'}\n"
                f"Статус: {preferred.status.value}\n"
                f"ID: {preferred.organization_id}\n\n"
                "Изменить название: /org_name Новое название\n"
                "Изменить тип: /org_type Новый тип")
    return text, {"inline_keyboard": [
        [{"text": "🔄 Обновить карточку", "callback_data": "cp:settings:organization"}],
        [{"text": "⬅️ Настройки", "callback_data": "settings:menu"}],
    ]}


def notification_preferences(*, settings_gateway, tenant_id: str, user_id: str, operation: str) -> tuple[str, dict]:
    if operation not in {"notifications_show", "notifications_toggle", "notifications_level"}:
        raise ValueError("unsupported notification operation")
    if settings_gateway is None:
        raise RuntimeError("canonical_notification_settings_gateway_missing")
    levels = ("info", "warn", "critical")
    key = SETTING_KEY

    def own_entry(rows):
        return next((item for item in rows if item["recipient_user_id"] == user_id
                     and item["channel"] == "telegram" and not item["business_id"]), None)

    if operation != "notifications_show":
        for _ in range(3):
            before = settings_gateway.get_value(tenant_id=tenant_id, key=key)
            entries = canonical_alert_subscriptions_value(before, tenant_id=tenant_id)
            current = own_entry(entries) or {
                "recipient_user_id": user_id, "channel": "telegram", "business_id": "",
                "enabled": False, "min_level": "warn", "code_filters": [], "user_scope": [],
            }
            updated = dict(current)
            if operation == "notifications_toggle":
                updated["enabled"] = not bool(current["enabled"])
            else:
                updated["min_level"] = levels[(levels.index(current["min_level"]) + 1) % len(levels)]
            entries = [row for row in entries if not (row["recipient_user_id"] == user_id and row["channel"] == "telegram" and not row["business_id"])] + [updated]
            if settings_gateway.compare_and_set_value(
                tenant_id=tenant_id, key=key, expected=before, value=entries,
            ):
                break
        else:
            raise RuntimeError("notification_preferences_concurrent_change")
    after = canonical_alert_subscriptions_value(
        settings_gateway.get_value(tenant_id=tenant_id, key=key), tenant_id=tenant_id,
    )
    own = own_entry(after)
    enabled, level = bool(own and own["enabled"]), own["min_level"] if own else "warn"
    text = ("🔔 Системные уведомления\n\nПолучатель: ваш Telegram-аккаунт\n"
            f"Оповещения: {'включены' if enabled else 'выключены'}\n"
            f"Минимальная важность: {level}\n\n"
            "Настройки относятся к служебным оповещениям, а не к рекламным рассылкам.")
    return text, {"inline_keyboard": [
        [{"text": "🔕 Отключить" if enabled else "🔔 Включить",
          "callback_data": "cp:settings:notifications:toggle"}],
        [{"text": "⚙️ Изменить важность", "callback_data": "cp:settings:notifications:level"}],
        [{"text": "⬅️ Настройки", "callback_data": "settings:menu"}],
    ]}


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
