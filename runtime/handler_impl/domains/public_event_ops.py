"""Public (online) events in the bot: create/publish, register, CRM projection, reminder links.

Ops of event_series@v1. Facts are stored as event_series@v1 tracked payloads (public_events steps are
``pub_*`` / ``channel_*`` and ignored by event_series.replay). CRM writes go only through the executor
effect ``ensure_customer_identity``; reminder links are issued only for CRM-projected registrations.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from application.business_flows import ad_media as am
from application.business_flows import admin as ad
from application.business_flows import event_series as es
from application.business_flows import visual_creatives as vc

LOGGER = logging.getLogger(__name__)

OWNER_EVENTS = frozenset({"pub_set_offer", "pub_paid", "pub_limits", "pub_message", "pub_send", "pub_notices", "pub_create", "pub_list", "pub_live", "pub_target", "pub_schedule", "pub_session_set", "pub_session_remove", "pub_cancel", "pub_cancel_yes"})
PUB_OPS = OWNER_EVENTS | {"pub_offer", "pub_offers", "pub_allow", "pub_revoke", "pub_register", "pub_links", "pub_verify", "pub_room", "pub_leave", "pub_leave_yes"}
# Real ad spend, business retirement and video: every op is owner-only (route flag) and OFF by default (dry run + event).
SPEND_OPS = frozenset({"spend_sync", "spend_prepare", "spend_consent", "spend_launch", "spend_stop", "spend_status", "spend_process", "spend_guard",
                       "goal_preview", "retire", "retire_confirm", "retire_cancel", "restore", "video", "event_ads"})
VISUAL_OPS = frozenset({"asset_set", "asset_show", "asset_send", "brand", "studio", "studio_note", "stage_visual", "gen", "content_mode"})
MEDIA_OPS = frozenset({"email_connect", "email_verify",
                       "email_test", "adproject"}) | SPEND_OPS | VISUAL_OPS
EMAIL_ENV = "BAI_EMAIL_EFFECTS_ENABLED"  # real e-mail sends: off by default, like BAI_PHOTO_DELIVERY_ENABLED


class _ExecutorCrm:
    """crm.CustomerRegistry-shaped adapter over the executor effect (no direct registry access here)."""

    def __init__(self, effects: Any, env: Any) -> None:
        self._fx, self._env = effects, env

    def _call(self, **kw: Any) -> dict[str, Any]:
        return self._fx.ensure_customer_identity(decision_id=str(self._env.decision.decision_id),
                                                 correlation_id=str(self._env.decision.correlation_id), **kw)

    def ensure_customer_identity(self, **kw: Any) -> Any:
        r = self._call(**kw)
        if not r.get("ok"):
            raise LookupError(str(r.get("reason") or "crm_unavailable"))
        return SimpleNamespace(customer=SimpleNamespace(customer_id=r["customer_id"]))

    def attach_identity(self, *, customer_id: str, **kw: Any) -> None:
        from contracts.customer import CustomerIdentityConflict
        r = self._call(customer_id=customer_id, **kw)
        if not r.get("ok"):
            raise CustomerIdentityConflict(str(r.get("reason")))


def _parts(arg: str, n: int) -> list[str]:
    p = [x.strip() for x in arg.split("|")]
    if len(p) < n or not all(p[:n]):
        raise ValueError("формат: " + " | ".join(["…"] * n))
    return p


def public_event_op(op: str, arg: str, *, body: dict[str, Any], effects: Any, env: Any, facts: Any, done: Any,
                    now_ms: int, event_store) -> Any:
    from application.business_flows import event_channels as ec
    from application.business_flows import event_consent as consent
    from application.business_flows import event_owner_flow as eo
    from application.business_flows import public_events as pe

    tenant_id, user_id = str(body["tenant_id"]), str(body["user_id"])
    platform = str(body.get("channel") or "telegram")
    now = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
    payloads = facts("event_series@v1")
    b = pe.replay(payloads)
    business, subject = str(body.get("business_id") or ""), f"{platform}:{user_id}"
    verified_customer_id = None
    if platform not in ec.PLATFORMS:
        from application.business_autonomy.provider_messaging_binding import PRIVATE_EVENT_RECIPIENTS
        from contracts.messaging_channels import private_event_recipient
        from crm.customer_registry import CustomerRegistry
        account = str(body.get("provider_account_id") or "")
        if op in OWNER_EVENTS or platform not in PRIVATE_EVENT_RECIPIENTS or not business or not private_event_recipient(platform, user_id, account) or not account:
            return {"ok": False, "status": "blocked", "reason": "event_private_channel_unverified_or_unsupported"}
        verified_customer_id = CustomerRegistry.active_identity_owner(event_store, tenant_id=tenant_id, business_id=business,
            channel=platform, external_subject=user_id, provider_account_id=account)
        if not verified_customer_id:
            return done("Не удалось подтвердить Ваш аккаунт в этом бизнесе. Обратитесь к владельцу.")
        subject = pe.verified_registration_subject(platform, business, account, user_id)
        if op == "pub_verify":
            return done("Подключение автоматических напоминаний в этом канале пока недоступно.")

    def authorized(actor, scope):
        return consent.organizer_allowed(event_store, tenant_id, actor, scope)

    if op in OWNER_EVENTS and not authorized(user_id, business):
        return done("Недостаточно прав для управления событием. Выберите бизнес через /sales_business.")
    if op == "pub_notices":
        return _event_notices(body, effects, env, payloads, business, now, done)
    if op == "pub_list":
        rows = [[(e.title[:45], f"pev:live:{e.slug}")] for e in b.events.values()
                if e.creator == user_id and e.business_id == business and e.status == "published"]
        return done("Публичные события. Создать и опубликовать — /event_create Название | ГГГГ-ММ-ДД ЧЧ:ММ | Europe/Moscow",
                    rows=rows[-30:] + [[("К встречам", "cpm:events")]])
    if op == "pub_create":  # title | YYYY-MM-DD HH:MM | Europe/Moscow
        title, when, tz = _parts(arg, 3)[:3]
        from zoneinfo import ZoneInfo
        try:
            starts = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(tz))
        except (KeyError, ValueError):
            return done("Проверьте дату и часовой пояс события.")
        created, published = eo.create_and_publish(title=title, starts_at=starts, timezone_name=tz, now=now,
                                                   connections=[], notify=False, business_id=business)
        previous = b.events.get(created["event_id"])
        if previous:
            if previous.status != "draft" or previous.creator != user_id or not any(
                p.get("event_id") == previous.event_id and p.get("publish_on_create") for p in payloads
            ):
                return done("Событие с таким названием и временем уже существует. Проверьте /events.")
            created["slug"], published = previous.slug, eo.publish_draft(payloads, previous.event_id, now=now)
        else:
            result = done(f"🗓 Событие создано: {title}", {**created, "created_by_member_id": user_id, "publish_on_create": True})
            if not (result.get("ok") or result.get("event_recorded")):
                return result
        return done(f"📣 Опубликовано. Регистрация: /event_register {created['slug']} | имя | email", published,
                    [[("Управление событием", f"pev:live:{created['slug']}")]])
    if op == "pub_register":  # slug | name | email   (consent = sending the command with email)
        slug, name, email = _parts(arg, 3)[:3]
        event = pe.by_slug(b, slug)
        if business and event.business_id != business:
            return done("Событие недоступно в этом бизнесе.")
        if event.status != "published":
            return done("Событие отменено.")
        prior = [r for r in b.registrations.values() if r.event_id == event.event_id and r.status == "registered" and r.registered_by == subject]
        if len(prior) > 1:
            return done("Нужна проверка регистрации организатором.")
        if prior:
            reg = prior[0]
            if not pe.registration_email_matches(reg, email):
                return done("Вы уже зарегистрированы. Для восстановления введите тот же email.")
            if verified_customer_id and reg.customer_id not in {None, verified_customer_id}:
                return done("Регистрация изменилась. Обратитесь к организатору.")
            if reg.customer_id:
                return done("ℹ️ Вы уже зарегистрированы.", rows=[[('Напоминания', f"pev:links:{slug}"), ('Войти', f"pev:room:{slug}")]])
            registration_id = reg.registration_id
        else:
            fact, _token = pe.register(b, slug=slug, name=name, email=email, consent=True, now=now)
            if fact is None:
                return done("Не удалось подтвердить новую регистрацию. Обратитесь к организатору.")
            fact = {**fact, "registered_by": subject}
            registration_id = fact["registration_id"]
            result = done("✅ Регистрация сохранена.", fact, [[("Войти", f"pev:room:{slug}"), ("Отменить регистрацию", f"pev:leave:{slug}")]])
            if not result.get("event_recorded"):
                return result
        # Never construct ownership from the optimistic local fact. Re-read the canonical
        # stored registration (also covers a lost reply or a concurrent registration attempt).
        b = pe.replay(facts("event_series@v1"))
        reg = b.registrations.get(registration_id)
        current = b.events.get(event.event_id)
        if not (reg and current and current.status == "published" and reg.status == "registered" and
                reg.event_id == current.event_id and current.business_id == event.business_id and reg.registered_by == subject and pe.registration_email_matches(reg, email)
                and (not verified_customer_id or reg.customer_id in {None, verified_customer_id})):
            return done("Регистрация изменилась. Обратитесь к организатору.")
        if reg.customer_id:
            return done("ℹ️ Вы уже зарегистрированы.", rows=[[('Напоминания', f"pev:links:{slug}"), ('Войти', f"pev:room:{slug}")]])
        actor = {"member_id": current.creator} if authorized(current.creator, current.business_id) else None
        business_id = current.business_id or tenant_id
        try:
            cid, cf = pe.attach_registration_to_customer(_ExecutorCrm(effects, env), b, registration_id,
                                                         tenant_id=tenant_id, business_id=business_id,
                                                         email=email, actor=actor, verified_customer_id=verified_customer_id)
        except LookupError as exc:
            return done(f"ℹ️ Карточка клиента не создана ({exc}); регистрация действует. Повторите /event_register с тем же email.")
        if not cid:
            return done("ℹ️ Карточка клиента не создана: нет активного сотрудника; регистрация действует.")
        latest = pe.replay(facts("event_series@v1"))
        checked, current_event = latest.registrations.get(registration_id), latest.events.get(current.event_id)
        if verified_customer_id and CustomerRegistry.active_identity_owner(event_store, tenant_id=tenant_id, business_id=business, channel=platform, external_subject=user_id, provider_account_id=account) != verified_customer_id:
            return done("Регистрация изменилась. Обратитесь к организатору.")
        if not checked or not current_event or checked.status != "registered" or checked.registered_by != subject or current_event.status != "published" or checked.customer_id not in {None, cid}:
            return done("Регистрация изменилась. Обратитесь к организатору.")
        detail = f"Вход: /event_room {slug}. Автоматические напоминания пока недоступны." if verified_customer_id else "Напоминания в мессенджер: /event_links " + slug
        return done("👤 Клиент привязан к регистрации. " + detail, cf[0] if not checked.customer_id else None,
                    [[("Напоминания", f"pev:links:{slug}"), ("Предложения", f"pev:offers:{slug}")]])
    if op == "pub_verify":
        active = {k: r for k, r in b.registrations.items() if (e := b.events.get(r.event_id)) and e.status == "published"
                  and (not business or e.business_id == business)}
        ch = ec.consume(payloads, {}, token=ec.extract_token(arg) or "", platform=platform, external_subject=user_id,
                        now_ms=now_ms, registrations=active)
        return done(f"✅ {platform}: напоминания о событии придут сюда.", ch)
    slug, _, target = arg.partition("|")
    ev = pe.by_slug(b, slug.strip())
    if business and ev.business_id != business:
        return done("Событие недоступно в этом бизнесе.")
    if ev.status != "published" and op not in {"pub_revoke", "pub_offers"}:
        return done("Событие отменено.")
    if op in OWNER_EVENTS:
        if ev.creator != user_id or ev.business_id != business:
            return done("Управление доступно только создателю события.")
        if op in {"pub_schedule", "pub_session_set", "pub_session_remove"}:
            return done(*eo.schedule_editor(payloads, ev, op, target.strip(), now=now))
        if op == "pub_limits":
            return done(*consent.campaign_controls(payloads, ev, target.strip()))
        if op == "pub_set_offer":
            change = pe.set_offer(ev, target)
            return done("Ссылка на предложение обновлена." if change["offer_url"] else "Предложение убрано.", change)
        if op == "pub_paid":  # slug | payment reference from /pay
            text, fs = consent.event_payment(payloads, ev, ad.replay(facts("business_admin@v1")).payments, target, now=now)
            return done(text, {"step": "batch", "facts": fs} if fs else None)
        if op in {"pub_message", "pub_send"}:
            return _campaign(ev, op, target.strip(), payloads, now_ms, effects, env, tenant_id, facts, done, authorized)
        if op == "pub_target":
            if eo.sessions_of(payloads, ev.event_id):
                return done("Укажите комнаты отдельно для каждой сессии.")
            return done("Ссылка обновлена.", pe.set_join_target(b, ev.event_id, target.strip()))
        if op == "pub_live":
            from application.public_site.event_landing_registry import web_funnel
            text, rows = eo.owner_screen(payloads, ev, consent.funnel(payloads, ev.event_id))
            text += consent.sources_text(payloads, ev.event_id, business_id=business)
            web = web_funnel(event_store, tenant_id, business, ev.event_id, webinar_only=True)
            if web["active"] or web["cancelled"]:
                text += (f"\nЗаявки с сайта — {web['active']}, отменено — {web['cancelled']}. "
                         f"Запросов входа — {web['joins']}, предложения — {web['offers']}.")
            return done(text, rows=rows)
        if op == "pub_cancel_yes":
            return done("Событие отменено.", {"step": "batch", "facts": pe.cancel(b, ev.event_id)})
        return done(f"Отменить событие «{ev.title}» для всех?", rows=[[("Да, отменить", f"pev:cancel_yes:{ev.slug}"), ("Назад", f"pev:live:{ev.slug}")]])
    regs = [r for r in b.registrations.values() if r.event_id == ev.event_id and r.status == "registered"
            and r.registered_by == subject]
    if len(regs) != 1 or verified_customer_id and regs[0].customer_id != verified_customer_id:
        return done(f"На событие нет вашей привязанной регистрации. /event_register {ev.slug} | имя | email")
    reg, = regs
    if verified_customer_id and op in {"pub_links", "pub_allow"}:
        return done(f"Автоматические напоминания и предложения в этом канале пока недоступны. Вход: /event_room {ev.slug}")
    room_customer = verified_customer_id
    if op in {"pub_room", "pub_offer"} and platform in {"telegram", "vk", "max"} and body.get("provider_account_id"):
        from crm.customer_registry import CustomerRegistry
        account = str(body["provider_account_id"])
        room_customer = CustomerRegistry.active_identity_owner(event_store, tenant_id=tenant_id, business_id=business,
            channel=platform, external_subject=user_id, provider_account_id=account)
        if not room_customer or not reg.customer_id:
            return done("Не удалось подтвердить Ваш аккаунт в этом бизнесе.")
        body["_booking_native"] = True
    if op == "pub_offer":
        if not ev.offer_url or target.strip() != ev.offer_stamp:
            return done("Предложение недоступно или изменилось.")
        if room_customer:
            body["_event_participant_room"] = {"account": account, "customer_id": room_customer,
                "registration_id": reg.registration_id, "offer_stamp": ev.offer_stamp}
        return done(eo.participant_offer_text(ev), consent.mark(reg.registration_id, "offer_clicked"))
    if verified_customer_id and op == "pub_offers":
        rows = [[("Отозвать по всем каналам", f"pev:revoke:{ev.slug}")]]
        if ev.offer_url and ev.status == "published":
            rows.insert(0, [("Открыть предложение", f"pev:offer:{ev.slug}:{ev.offer_stamp}")])
        return done("Предложения по запросу. Автоматические рассылки в этом канале недоступны.", rows=rows)
    if op in {"pub_offers", "pub_allow", "pub_revoke"}:
        return done(*consent.preference(b, payloads, reg, platform, op, target.strip(), now))
    if op == "pub_leave":
        return done(f"Отменить свою регистрацию на «{ev.title}»?", rows=[[("Да, отменить", f"pev:leave_yes:{ev.slug}")]])
    if op == "pub_leave_yes":
        return done("Регистрация отменена.", {"step": "batch", "facts": pe.cancel_registration(reg)})
    if op == "pub_room":
        if not eo.join_ready(payloads, ev.event_id) or pe.is_managed(ev):
            return done("Ссылка для входа пока недоступна.")
        if room_customer:
            body["_event_participant_room"] = {"account": account, "customer_id": room_customer, "registration_id": reg.registration_id,
                                               "schedule_revision": ev.schedule_revision}
        return done(eo.live_text(eo.live_snapshot(payloads, ev.slug)), consent.mark(reg.registration_id, "join_clicked"))
    if op == "pub_links":
        if not reg.customer_id:
            raise ValueError("нет вашей привязанной регистрации на это событие")
        tokens, ch = ec.issue_for_registration(b, reg.registration_id, now_ms=now_ms)
        if ch is None:
            raise ValueError("ссылки недоступны")
        rows = "\n".join(f"{p}: /event_verify {ec.PREFIX}{t}" for p, t in tokens.items())
        return done(f"🔗 Ссылки для напоминаний (1 час, одноразовые):\n{rows}", ch)
    raise ValueError("unknown op")


def _event_notices(body, effects, env, history, business, now, done):
    """Reminders and schedule changes for registered participants; every attempt is recorded and never repeated blindly."""
    from application.business_flows.event_notifications import due_event_notices
    from runtime.handler_impl.domains.admin_ops import _card_outcome

    due, sent, pending = due_event_notices(history, business_id=business, now=now), 0, 0
    for n in due:
        channel, peer = n["channel"], n["recipient"]
        route = {"_event_notice": {"key": n["key"]}, "_provider_native": {"chat_id": ""} if channel == "max" else {"peer_id": peer}}
        try:
            out = effects.send_message(**_ids(body, env), business_id=business, channel=channel, user_id=peer, text=n["text"],
                                       channel_policy=None, track_payload=route if channel != "telegram" else None)
            outcome = _card_outcome(delivery=out, ok=True)
            mode = (out.get("meta") or {}).get("mode") if isinstance(out, dict) else ""
            state = "sent" if outcome["ok"] else "pending" if mode in {"approval_required", "in_progress", "queued", "accepted"} else ""
        except OSError:  # the message may have left: never send it twice
            outcome, state = {"ok": False}, "unknown"
        body.setdefault("_scheduled_deliveries", []).append(outcome)
        if not state:
            continue  # refused before sending: the next run tries again
        sent, pending = sent + (state == "sent"), pending + (state != "sent")
        effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id, user_id=str(body["user_id"]),
                            event_type="event_series@v1", payload={"step": "event_notice", "state": state, "tenant_id": str(body["tenant_id"]),
                            "business_id": business, **{k: n[k] for k in ("key", "event_id", "registration_id", "kind", "channel")}})
    return done(f"⏰ Извещения о мероприятиях: отправлено {sent} из {len(due)}. Ожидают согласования или доставки — {pending}.")


def _campaign(ev, op, target, history, now, effects, env, tenant, facts, done, authorized):
    from functools import partial
    from secrets import token_hex

    from application.business_flows import event_consent as consent
    from runtime.handler_impl.domains.admin_ops import _card_outcome

    preview = op == "pub_message"
    if preview:
        group, _, message = map(str.strip, target.partition("|"))
    else:
        draft = consent.campaign_preview(history, ev, target)
        if not draft or not 0 <= now - draft["at"] < 900_000:
            return done("Предпросмотр недоступен. Создайте новый через /event_message.")
        group, message = draft["group"], draft["message"]
    key, text, peers = consent.campaign(history, ev, group, message)
    if not preview and target != key:
        return done("Предпросмотр изменился. Проверьте группу, настройки и бренд перед отправкой.")
    if not peers:
        return done("Нет подтверждённых получателей с актуальным согласием.")
    if any(p.get("step") == "event_send_started" and p["key"] == key for p in history):
        return done("Рассылка уже запускалась. Повтор заблокирован.")
    if preview:
        counts = " · ".join(f"{c} — {sum(ch == c for ch, _ in peers)}" for c in sorted({ch for ch, _ in peers}))
        url = f"\nКнопка «Открыть предложение» покажет {ev.offer_url}" if ev.offer_url else ""
        return done(f"Предпросмотр · группа {group} · получателей {len(peers)}\n{counts}\n{text}{url}"
                    f"\nПодтвердить в течение 15 минут — /event_send {ev.slug} | {key}",
                    {"step": "event_preview", "key": key, "event_id": ev.event_id, "business_id": ev.business_id,
                     "group": group, "message": message, "at": now},
                    [[("Подтвердить отправку", f"pev:send:{ev.slug}:{key}"), ("Назад", f"pev:live:{ev.slug}")]])
    attempt = token_hex(16)
    binding = {"key": key, "event_id": ev.event_id, "attempt": attempt}
    started = done("Запускаю рассылку.", {"step": "event_send_started", "decision_id": str(env.decision.decision_id), **binding})
    if not (started.get("ok") or started.get("event_recorded")):
        return started

    current = partial(consent.campaign_current, facts, authorized, ev, group, message, key, attempt)
    confirmed = pending = 0
    for channel, peer in peers:
        if not current():
            break
        guard = partial(consent.campaign_transport_guard, destination=(channel, peer), text=text, current=current)
        route = {"_event_campaign": binding, "_provider_native": {"chat_id": ""} if channel == "max" else {"peer_id": peer}}
        try:
            out = effects.send_message(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                tenant_id=tenant, business_id=ev.business_id, channel=channel, user_id=peer, text=text,
                track_payload=route if channel != "telegram" else None,
                transport_guard=guard, reply_markup=consent.campaign_markup(ev))
        except OSError:
            break  # Ambiguous transport result. Never resend under the same confirmation.
        meta = out.get("meta") or {}
        confirmed += _card_outcome(delivery=out, ok=True)["ok"] and meta.get("delivery_finalized") is True
        pending += meta.get("mode") in {"approval_required", "in_progress", "queued", "accepted"}
    return done(f"Подтверждено каналом — {confirmed} из {len(peers)}. Ожидают согласования или доставки — {pending}.",
                {"step": "event_send_result", "event_id": ev.event_id, "key": key, "confirmed": confirmed, "pending": pending, "total": len(peers)})


def _ids(body: dict[str, Any], env: Any) -> dict[str, str]:
    return {"decision_id": str(env.decision.decision_id), "correlation_id": str(env.decision.correlation_id),
            "tenant_id": str(body["tenant_id"])}


def _owner_reference(value: str) -> bool:
    """A stored file, an https address or a Telegram file id. Never a path on the server: it would be read and sent out."""
    from urllib.parse import urlsplit

    from application.business_flows.media_library import is_reference

    ref = str(value or "")
    if is_reference(ref):
        return True
    if any(c.isspace() or ord(c) < 32 for c in ref) or not 0 < len(ref) <= 2048 or "\\" in ref:
        return False
    if "/" not in ref and "." not in ref and ":" not in ref:
        return True
    url = urlsplit(ref)
    return url.scheme == "https" and bool(url.hostname) and url.port != 0 and "@" not in url.netloc


def participant_visual(body: dict[str, Any], effects: Any, env: Any, message: dict[str, Any]) -> None:
    """The picture goes right before its text. The text is the message itself, so a failed picture never holds it back."""
    send, ref, peer = getattr(effects, "send_photo", None), str(message.get("visual") or ""), str(message["to"])
    if not ref or not callable(send) or not peer.isdecimal() or not _owner_reference(ref):
        return
    try:
        out = send(**_ids(body, env), business_id=str(body.get("business_id") or body["tenant_id"]), user_id=peer, path=ref, caption=None, channel="telegram")
    except (OSError, RuntimeError, ValueError):
        LOGGER.warning("event visual was not sent", exc_info=True, extra={"key": message["key"]})
        return
    if not isinstance(out, dict) or not out.get("ok"):
        LOGGER.warning("event visual was not sent", extra={"key": message["key"], "error": str((out or {}).get("meta") or "")[:200]})


def _asset_send(body, effects, env, done, asset, caption, ids):
    """Owner preview of a stored visual. The photo effect is executor-owned and a dry run until the flag is on."""
    if asset is None:
        raise ValueError("визуал не найден: /event_asset ev | stage | slot | image | ref")
    ref = str(asset["media_reference"])
    if asset["source"] != "generated" and not _owner_reference(ref):
        return done("ℹ️ Этот визуал сохранён в старом виде. Пришлите файл с подписью /event_asset код | этап | место.")
    if asset["kind"] != "image" and not ref.startswith("media:"):
        return done(f"🎬 Предпросмотр видео · ревизия {asset['revision']}\n{ref}" if ref.startswith("https://") else
                    "ℹ️ Пришлите ролик с подписью /event_asset код | этап | место. Создать ролик: /event_video событие | описание.")
    send = getattr(effects, "send_photo", None)
    if send is None:
        return done("🔒 Отправка фото недоступна в этом исполнителе.")
    out = send(**ids, business_id=str(body.get("business_id") or body["tenant_id"]), user_id=str(body["user_id"]),
               path=str(asset["media_reference"]), caption=caption, channel=str(body.get("channel") or "telegram"))
    if pending := _photo_pending(out):
        return done(pending)
    if not isinstance(out, dict) or not out.get("ok"):
        return done("⚠️ Фото не отправлено: " + str((out or {}).get("reason") or "ошибка доставки"))
    if out.get("status") == "dry_run":
        return done("🔒 Отправка фото выключена (BAI_PHOTO_DELIVERY_ENABLED): показал бы это изображение, но ничего не ушло.")
    return done("🖼 Изображение отправлено." if asset["kind"] == "image" else "🎬 Ролик отправлен.")


def _gen_submit(gens, member, rid, now_ms, put, send):
    """Owner-confirmed submission of ONE prepared receipt: begin (fact) -> executor gateway call -> remember job."""
    import json


    r = vc.gen_get(gens, member, rid)
    payload = json.loads(r.provider_payload_json)
    if payload.get("kind") != "image":
        raise ValueError("видео создаётся отдельно: /event_video событие | описание")
    r, begin = vc.gen_begin_submission(gens, member, rid, now_ms=now_ms)
    if not begin:
        return put(f"ℹ️ Заявка {r.id} уже в состоянии «{r.status}»: повторная отправка не делается.", [])
    started = put("⏳ Отправляю заявку в визуальный шлюз…", begin)
    if not isinstance(started, dict) or not started.get("ok"):
        return started
    try:
        out = send(prompt=str(payload["brief"]["prompt"]), country_code=str(payload.get("country_code") or r.country_code),
                   brand_context=r.brand_context, **({"frozen_prompt": True} if r.studio else {}))
        job = out.get("job") if isinstance(out, dict) else None
    except Exception:  # noqa: BLE001 - outcome unknown: stay "submitting", never resubmit blindly
        job = None
    if not isinstance(job, dict) or not job.get("id"):
        return put("⚠️ Шлюз не подтвердил приём: заявка остаётся «в отправке», повтор запрещён (возможна оплата).", [])
    return _remember_job(gens, member, rid, now_ms, put, job)


def _remember_job(gens, member, rid, now_ms, put, job):

    current, fs = vc.gen_remember_job(gens, member, rid, source_job_id=str(job["id"]), provider_status=str(job.get("status")),
                                     provider_error_code=str(job.get("error_code") or ""), now_ms=now_ms)
    hint = f"\n/gen refresh {rid}" if current.status in {"queued", "running"} else ""
    if current.status == "succeeded":
        hint = f"\nПолучить изображение — /gen receive {rid}"
    if job.get("status") == "failed" and current.status == "running":
        hint += f"\nПриём не подтверждён. Возможна оплата. Закрыть без повтора — /gen abandon_ambiguous {rid}"
    step = "receive" if current.status == "succeeded" else "refresh"
    rows = [[("Получить изображение" if step == "receive" else "Проверить статус", f"cpg:{step}:{rid}")]] if hint else []
    return put(f"🖼 Заявка {rid}: задача {job['id']} — {current.status}.{hint}", fs, rows)


def _photo_pending(out):
    mode = (out.get("meta") or {}).get("mode") if isinstance(out, dict) else None
    if mode == "approval_required":
        return "Требуется подтверждение отправки владельцем. Проверьте согласования."
    if mode in {"queued", "accepted", "in_progress"}:
        return "Запрос принят. Доставка изображения пока не подтверждена."
    return None


def _gen_op(arg, gens, member, now_ms, put, send, poll, receive, claim):

    verb, _, rid = arg.partition(" ")
    verb, rid = verb.strip().casefold(), rid.strip().lower()
    if verb == "submit":
        return _gen_submit(gens, member, rid, now_ms, put, send)
    if verb == "show":
        r = vc.gen_get(gens, member, rid) if rid else vc.gen_active(gens, member)
        if not r:
            return put("🧾 Активной заявки на изображение нет.", [])
        step = {"queued": "refresh", "running": "refresh", "succeeded": "receive"}.get(r.status)
        return put(f"🧾 Заявка {r.id}: {r.status}" + (f"\n/gen {step} {r.id}" if step else ""), [])
    r = vc.gen_get(gens, member, rid)
    if verb == "receive":
        claimed, fs = vc.gen_claim_delivery(gens, member, rid, now_ms=now_ms)
        if not claimed or not r.source_job_id:
            return put("Заявка не готова или выдача уже запрошена.", [])
        started = claim(fs)
        if not isinstance(started, dict) or not started.get("ok"):
            return started
        try:
            out = receive(r.source_job_id)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            out = {}
        ledger = vc.gen_replay(fs, into=gens)
        if not isinstance(out, dict):
            out = {}
        if pending := _photo_pending(out):
            return put(pending, [])
        if out.get("status") == "dry_run":
            return put("Выдача фото выключена.", vc.gen_authorize_redelivery(ledger, member, rid, now_ms=now_ms)[1])
        if out.get("status") != "verified" or not out.get("ok") or not (out.get("meta") or {}).get("delivery_finalized"):
            return put(f"Доставка не подтверждена. Проверьте чат. Разрешить повтор — /gen redeliver {rid}", [])
        rows = [[("Создать ещё", "cps:open"), ("К рекламе", "cpm:growth")]]
        if r.studio:
            rows.insert(0, [("Изменить стиль", f"cps:styles:{rid}"), ("Другой вариант", f"cps:again:{rid}")])
        return put("Изображение доставлено.", vc.gen_mark_delivered(ledger, member, rid, now_ms=now_ms)[1], rows)
    if verb in {"refresh", "abandon_ambiguous"}:
        if not r.source_job_id or r.status not in {"queued", "running"}:
            return put(f"Заявка {rid}: {r.status}. Запрос не требуется.", [])
        job = poll(r.source_job_id)
        if verb == "abandon_ambiguous":
            ok, fs = vc.gen_abandon_ambiguous(gens, member, rid, job_status=job["status"], job_error_code=job.get("error_code"))
            return put("Заявка закрыта без повторной отправки." if ok else "Состояние не подтверждено. Заявка сохранена.", fs)
        return _remember_job(gens, member, rid, now_ms, put, job)
    steps = {"claim": lambda: vc.gen_claim_delivery(gens, member, rid, now_ms=now_ms),
             "redeliver": lambda: vc.gen_authorize_redelivery(gens, member, rid, now_ms=now_ms),
             "abandon": lambda: vc.gen_abandon(gens, member, rid)}
    if verb == "delivered":
        _, fs = vc.gen_mark_delivered(gens, member, rid, now_ms=now_ms)
        return put("✅ Доставка отмечена.", fs)
    if verb not in steps:
        raise ValueError("формат: /gen show|submit|refresh|receive|abandon_ambiguous|claim|redeliver|abandon|delivered [id]")
    ok, fs = steps[verb]()
    return put("✅ Готово." if ok else "ℹ️ Без изменений: заявка в другом состоянии.", fs)


def _email_op(op, arg, *, body, effects, env, facts, done, now_ms, put):
    from application.business_flows import native_channels as nc
    from runtime.platform.config.env_flags import env_bool

    conns = nc.email_replay(facts("event_series@v1"))
    if op == "email_connect":  # sender | host | port | username_ref | password_ref | ssl|starttls | name
        p = [x.strip() for x in arg.split("|")]
        if len(p) < 5:
            raise ValueError("формат: /email_connect from@x.ru | smtp.x.ru | 465 | env:SMTP_USER | env:SMTP_PASS | ssl")
        conn, fs = nc.provision_email_smtp(sender_email=p[0], smtp_host=p[1], smtp_port=int(p[2]), username_ref=p[3],
                                           password_ref=p[4], security=p[5] if len(p) > 5 and p[5] else "ssl",
                                           sender_name=p[6] if len(p) > 6 else "")
        return put(f"📧 Подключение {conn.id} сохранено как «ожидает проверки» (пароль не хранится, только ссылка). "
                   f"Проверить: /email_verify {conn.id}", fs)
    if op == "email_verify":
        if not env_bool(EMAIL_ENV, False):
            return put(f"🔒 Проверка SMTP выключена ({EMAIL_ENV}): подключение осталось «ожидает проверки».", [])
        probe = getattr(effects, "email_smtp_probe", None)
        if probe is None:
            return put("🔒 SMTP-проверка недоступна в этом исполнителе: подключение осталось «ожидает проверки».", [])
        _, fs = nc.verify_and_activate_email_smtp(conns, arg.strip(), lambda c: _probe(probe, c, body, env))
        return put("✅ SMTP принят, подключение активно.", fs)
    cid, to, subject, text = (x.strip() for x in (arg.split("|") + ["", "", "", ""])[:4])  # email_test
    target = conns.get(cid) if to and subject and text and es_target(conns, cid, to) else None
    if target is None:
        raise ValueError("формат: /email_test conn_id | кому | тема | текст (подключение должно быть активным)")
    if not env_bool(EMAIL_ENV, False):
        return put(f"🔒 Отправка писем выключена ({EMAIL_ENV}): письмо «{subject}» для {to} записано, но не отправлено.",
                   [{"step": "email_dry_run", "connection_id": cid, "to": to, "subject": subject}])
    sent = _smtp_send(effects, target, body, env, to=to, subject=subject, text=text)
    return put("📨 Письмо передано исполнителю." if sent else "⚠️ Письмо не отправлено.",
               [{"step": "email_sent", "connection_id": cid, "to": to, "subject": subject}] if sent else [])


def _smtp_send(effects, conn, body, env, *, to, subject, text) -> bool:
    """One letter from the business's own verified mailbox, through the executor."""
    out = effects.email_smtp_send(**_ids(body, env), host=conn.host, port=conn.port, security=conn.security, connection_id=conn.id,
                                  username_ref=conn.username_ref, password_ref=conn.password_ref, sender_email=conn.sender_email,
                                  recipient=to, subject=subject, text=text)
    return isinstance(out, dict) and out.get("ok") is True


def send_business_email(body, effects, env, event_store, *, to, subject, text) -> tuple[bool, str]:
    from application.business_flows import native_channels as nc
    from application.business_flows.projection import flow_payloads
    from runtime.platform.config.env_flags import env_bool

    conns = [c for c in nc.email_replay(flow_payloads(event_store, tenant_id=body["tenant_id"], event_type="event_series@v1",
                                                      business_id=str(body.get("business_id") or "") or None)).values() if c.status == "active"]
    if len(conns) != 1:
        return False, "📧 Нужна одна активная почта бизнеса: /email_connect, затем /email_verify"
    if not env_bool(EMAIL_ENV, False):
        return False, f"🔒 Отправка писем выключена ({EMAIL_ENV}): письмо не отправлено."
    ok = _smtp_send(effects, conns[0], body, env, to=nc.normalize_email(to), subject=subject, text=text)
    return ok, "📨 Письмо отправлено партнёру." if ok else "⚠️ Письмо не отправлено."


def business_page_url(body) -> str:
    from application.business_flows.native_channels import public_origin_ready
    from application.business_flows.public_business_entry import entry_url, public_web_base

    base, business = public_web_base(), str(body.get("business_id") or "")
    return entry_url(public_base_url=base, business_id=business) if business and public_origin_ready(base) else ""


def web_lead(body, effects, env, *, event_store, now_ms: int):
    """Website form -> canonical customer + one inbound lead. Nobody is messaged: the owner sees it in /leads."""
    from application.business_flows import public_business_entry as entry
    from application.business_flows.projection import flow_rows
    from application.organization.registry import active_businesses
    from contracts.action_budget import SCHEDULED_INTERNAL_ONLY
    from contracts.customer import CustomerIdentityConflict
    from crm.customer_registry import CustomerRegistry

    tenant_id, business_id = str(body["tenant_id"]), str(body.get("business_id") or "")
    if business_id not in active_businesses(event_store, tenant_id=tenant_id):
        return {"ok": False, "status": "rejected", "reason": "public_business_unavailable"}
    rows = flow_rows(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1", business_id=business_id)
    if sum(p.get("surface") == "public_business_entry" and now_ms - ts < 86_400_000 for ts, p in rows) >= entry.DAILY_LEAD_LIMIT:
        return {"ok": False, "status": "rejected", "reason": "public_business_daily_limit"}
    crm, scope = _ExecutorCrm(effects, env), {"tenant_id": tenant_id, "business_id": business_id}

    def ensure(*, customer_id, **identity):
        if customer_id is None:
            return crm.ensure_customer_identity(**scope, **identity).customer.customer_id
        crm.attach_identity(customer_id=customer_id, **scope, **identity)
        return customer_id

    try:
        fact = entry.capture_lead([p for _, p in rows], business_id=business_id, form=entry.clean_form({**dict(body.get("form") or {}), "consent": "yes"}),
                                  find_customer=lambda ch, s: CustomerRegistry.active_identity_owner(event_store, channel=ch, external_subject=s, **scope),
                                  ensure_customer=ensure)
    except (ValueError, PermissionError, LookupError, CustomerIdentityConflict) as exc:
        return {"ok": False, "status": "rejected", "reason": f"public_lead_{type(exc).__name__}"}
    if fact is None:
        return {"ok": True, "status": SCHEDULED_INTERNAL_ONLY}
    saved = effects.track_event(decision_id=str(env.decision.decision_id), correlation_id=str(env.decision.correlation_id), user_id=str(body["user_id"]),
                               event_type="sales_pipeline@v1", payload={**fact, **scope, "user_id": str(body["user_id"])})
    return {"ok": bool((saved or {}).get("ok")), "status": SCHEDULED_INTERNAL_ONLY}


def read_ucr_attendance(effects, body, env, *, conference: str, participant: str) -> dict[str, Any]:
    from application.business_flows.public_events import ucr_conference_integration_id
    from interfaces.ucr.gateway import UcrGatewayConfigurationError

    try:
        integration = ucr_conference_integration_id()
    except UcrGatewayConfigurationError:
        return {"ok": False, "reason": "ucr_not_configured"}
    return dict(effects.read_conference_attendance(**_ids(body, env), conference_ref=conference, external_user_id=participant,
                                                   integration_id=integration) or {})


def ucr_attendance(effects, body, env, slot, arg, *, now_ms):
    from interfaces.ucr.attendance import attendance_fact, parse_attendance_observation

    parts = arg.split()
    if slot is None or len(parts) != 3:
        raise ValueError("формат: /attendance N ucr conference_id participant_id")
    read = read_ucr_attendance(effects, body, env, conference=parts[1], participant=parts[2])
    if not read.get("ok"):
        return "🔒 Сервер конференций выключен или не настроен: посещаемость не проверена.", None
    fact = attendance_fact(parse_attendance_observation(canonical_request=read["request"], result=read["result"],
                                                        observation_key=f"ucr:{parts[1]}", current_head=None), slot, now_ms=now_ms)
    return ("⏳ Клиент ещё на встрече: отметка появится после выхода." if fact is None else
            "🧾 Сервер конференций подтвердил: " + ("был на встрече" if fact["status"] == "attended" else "не пришёл")), fact


def _probe(probe: Any, conn: Any, body: dict[str, Any], env: Any) -> None:
    out = probe(**_ids(body, env), connection_id=conn.id, host=conn.host, port=conn.port, security=conn.security,
                username_ref=conn.username_ref, password_ref=conn.password_ref, sender_email=conn.sender_email)
    if not (isinstance(out, dict) and out.get("ok")):
        raise ValueError("SMTP отклонил учётные данные")


def es_target(conns: dict[str, Any], connection_id: str, email: str) -> dict[str, Any] | None:

    return es.resolve_email_target(conns, email_connection_id=connection_id, email=email)


def _adproject_op(arg, *, body, effects, env, facts, done, now_ms, put):
    from application.business_flows import ad_proposals as ap
    from application.business_flows.brand_discovery import load_brand

    member, verb, _, rest = str(body["user_id"]), *arg.partition(" ")
    drafts = ap.replay(facts("business_admin@v1"), business_id=str(body.get("business_id") or ""))
    projects = {k: v for k, v in am.eap_replay(facts("event_series@v1")).items() if v.publication_job_id in drafts}

    def pub(job_id: str) -> str | None:
        d = drafts.get(job_id)
        return None if d is None else {"blocked": "failed"}.get(d.status, "draft")

    p = [x.strip() for x in rest.split("|")]
    verb = verb.casefold()
    if verb in {"", "list"}:
        page = int(rest or 0)
        if not 0 <= page <= 999999:
            raise ValueError("номер страницы")
        saved = {v.publication_job_id: v.id for v in projects.values() if v.member_id == member and v.kind == "image"}
        rows = [[("✏️ " + d.title[:40], f"eap:show:{saved[d.draft_id]}") if d.draft_id in saved else
                 ("＋ " + d.title[:40], f"eap:create:{d.draft_id}")] for d in list(drafts.values())[::-1][page*8:page*8+8]]
        if page:
            rows.append([("Назад", f"eap:list:{page-1}")])
        if len(drafts) > page*8+8:
            rows.append([("Далее", f"eap:list:{page+1}")])
        return put("Макеты объявлений. ＋ создаёт макет из черновика и подтверждённого стиля. ✏️ открывает сохранённый. "
                   "Новый черновик — /ad_draft Заголовок | Текст | https://example.org", [], rows + [[("К рекламе", "cpm:advertising")]])
    if verb == "create":  # pub_job | kind | headline | body [| cta | layout | font]
        if len(p) <= 2 and p[0] in drafts:
            draft = drafts[p[0]]
            p = [p[0], p[1] if len(p) == 2 else "image", draft.title, draft.text]
        if not 4 <= len(p) <= 7:
            raise ValueError("формат: /adproject create код [| image | заголовок | текст | CTA | lower_card | auto]")
        brand = load_brand(facts("event_series@v1"), str(body.get("business_id") or ""))
        v, fs = am.create_project(projects, member, publication_job_id=p[0], publication_status=pub(p[0]), kind=p[1],
                                  headline=p[2], body=p[3], brand={k: getattr(brand, k) for k in am.DEFAULT_BRAND}, cta=p[4] if len(p) > 4 else "Записаться",
                                  layout=p[5] if len(p) > 5 and p[5] else "lower_card",
                                  preset=p[6] if len(p) > 6 and p[6] else brand.font_preset, now_ms=now_ms)
        return put(f"🎨 Проект {v.id}: «{v.headline}» ({v.status}, r{v.revision})\n/adproject show {v.id}", fs, [[("Посмотреть макет", f"eap:show:{v.id}")]])
    pid = p[0]
    v = am.get_project(projects, member, pid)
    if verb in {"show", "preview"} and v.status == "source_expired":
        return put(f"Проект {v.id}: source_expired. Источник устарел. /adproject new_source {v.id}", [])
    if verb == "show":
        rows = [[(label, f"eap:p:{v.id}:{v.revision}:{fmt}") for label, fmt in group] for group in (
            (("Квадрат", "square"), ("Лента", "feed")), (("История", "story"), ("Горизонтальный", "landscape"))
        )] + [[("🖼 В объявление", f"eap:ad:{v.id}")]] if v.kind == "image" and v.source_job_id else []
        hint = "Предпросмотр без публикации" if rows else f"Источник из студии — /adproject bind {v.id} | код задачи"
        return put(f"🎨 Проект {v.id}: {v.status}, r{v.revision}, источник: {v.source_job_id or '—'}\n{v.headline}\n{v.body}\n"
                   f"{v.cta} · {v.layout} · {v.font_preset} · {' '.join(v.brand().values())}\n"
                   f"/adproject edit {v.id} | Заголовок | Текст | Кнопка | Макет | Шрифт\n{hint}", [], rows + [[("К макетам", "cp:section:adproject")]])
    if verb in {"bind", "preview"} and body.get("business_id"):

        scoped = ap.business_facts(facts("event_series@v1"), body["business_id"])
        job_id = p[1] if verb == "bind" and len(p) == 2 else v.source_job_id
        if not job_id or not any(r.member_id == member and r.source_job_id == job_id and r.status in {"succeeded", "delivered"}
                                 for r in vc.gen_replay(es.expand(scoped)).values()):
            return put("Нужна готовая задача из вашей студии в этом бизнесе.", [])
    if verb == "preview":
        if not body.get("business_id") or v.kind != "image" or len(p) != 3 or p[1] != str(v.revision) or p[2] not in am.GOAL_FORMATS:
            return put("Откройте актуальную версию макета.", [])
        channel = body.get("channel") or "telegram"
        if channel not in {"telegram", "vk", "max"}:
            return put("Предпросмотр недоступен в этом канале.", [])
        if channel == "telegram":
            started = put("Подготавливаю макет без публикации.", [])
            if not started.get("ok"):
                return started
        try:
            out = effects.send_photo(**_ids(body, env), user_id=member, business_id=body["business_id"], path="",
                                     visual_job_id=v.source_job_id, channel=channel, render_preview=(v, p[2]), caption=f"{v.headline} · {p[2]}")
        except (OSError, ValueError, RuntimeError, TimeoutError):
            return put("Предпросмотр не подтверждён. Проверьте исходник и чат.", [])
        if isinstance(out, dict) and out.get("status") == "dry_run":
            return put("Выдача фото выключена.", [])
        if isinstance(out, dict) and out.get("status") == "verified" and out.get("ok") and (out.get("meta") or {}).get("delivery_finalized"):
            return put("Макет доставлен. Реклама не запускалась.", [])
        return put(_photo_pending(out) or "Доставка макета не подтверждена.", [])
    kw = {"publication_status": pub(v.publication_job_id), "now_ms": now_ms}
    if verb == "edit" and 2 <= len(p) <= 6:  # id | headline | body | cta | layout | font   (empty = keep)
        f = dict(zip(("headline", "body", "cta", "layout", "preset"), (x or None for x in p[1:6]), strict=False))
        v, fs = am.update_composition(projects, member, pid, **f, **kw)
    elif verb == "bind" and len(p) == 2:
        v, fs = am.bind_source(projects, member, pid, p[1], **kw)
    elif verb == "new_source":
        v, fs = am.prepare_source(projects, member, pid, **kw)
    elif verb == "finish":
        v, fs = am.finish_project(projects, member, pid, **kw)
    elif verb == "render":
        return _adproject_render(v, p, projects, member, body, effects, env, done, now_ms, put)
    else:
        raise ValueError("формат: /adproject create|show|edit|bind|new_source|finish|render ...")
    return put(f"🎨 Проект {v.id}: {v.status}, r{v.revision}", fs, [[("Посмотреть макет", f"eap:show:{v.id}")]])


def _poll_job(effects, body, env, job_id, kind):
    poll = getattr(effects, "poll_visual_creative", None)
    if not callable(poll) or not job_id:
        raise ValueError("Источник не привязан или шлюз недоступен")
    result = poll(**_ids(body, env), user_id=str(body["user_id"]), job_id=job_id)
    job = result.get("job") if isinstance(result, dict) else None
    if (not isinstance(job, dict) or job.get("scope_id") != body["tenant_id"] or job.get("id") != job_id
            or job.get("kind") != kind or not job.get("status") or type(job.get("asset_ready")) is not bool):
        raise ValueError("Шлюз не подтвердил состояние изображения")
    return job


def _adproject_render(v, p, projects, member, body, effects, env, done, now_ms, put):

    formats = am.render_formats(tuple(x for x in (p[1].split(",") if len(p) > 1 else ()) if x) or ("square",))
    if v.status == "source_expired":
        raise ValueError(f"источник устарел: /adproject new_source {v.id}")
    job = _poll_job(effects, body, env, v.source_job_id, v.kind)
    try:
        am.render_check(v, job_status=str(job.get("status")), asset_ready=bool(job.get("asset_ready")),
                        job_kind=str(job.get("kind")))
    except am.EditableAdSourceExpired as exc:
        _, fs = am.mark_expired(projects, member, v.id, expected_source_job_id=v.source_job_id, now_ms=now_ms)
        return put(f"⚠️ Источник устарел ({exc}). Новый источник: /adproject new_source {v.id}", fs)
    except am.EditableAdError as exc:
        return put(f"⚠️ Рендер не готов: {exc}", [])
    return put(f"🎨 Источник готов, ключ рендера {am.render_key(v, formats)[-12:]}. Открыть макет: /adproject show {v.id}", [])


def media_op(op: str, arg: str, *, body: dict[str, Any], effects: Any, env: Any, facts: Any, done: Any, now_ms: int,
             event_store: Any) -> Any:
    """Keep the business on the tracked envelope, including multi-fact generation transitions."""
    from application.business_flows import brand_discovery, event_consent
    from runtime.execution.context import current_execution_business_id
    from runtime.handler_impl.domains.admin_ops import member_businesses

    member, tenant = str(body["user_id"]), str(body["tenant_id"])
    business = str(body.get("business_id") or "").strip()
    history = facts("event_series@v1")
    if op in VISUAL_OPS:
        choices = member_businesses(event_store, tenant_id=tenant, actor=member)
        if not business and len(choices) == 1:
            business = body["business_id"] = next(iter(choices))
        if (business or choices or op in {"brand", "studio", "studio_note"}) and business not in choices:
            return done("Выберите доступный бизнес через /sales_business.")
        if current_execution_business_id() not in ("", business) or not event_consent.organizer_allowed(event_store, tenant, member, business):
            return done("Недостаточно прав для управления визуалами.")
        history = [item for item in history if (item.get("business_id") or "") == business]
    payloads = es.expand(history)
    st = es.replay(payloads)

    def put(text: str, fs: list[dict[str, Any]], rows=None) -> Any:
        if not fs:
            return done(text, rows=rows)
        change = fs[0] if len(fs) == 1 else {"step": "batch", "facts": fs}
        if op in VISUAL_OPS and business:
            change = {**change, "business_id": business}
        return done(text, change, rows)

    try:
        if op in {"studio", "studio_note"}:
            if op == "studio_note":
                if not arg.partition(" ")[2].strip():
                    raise ValueError("Добавьте уточнение после номера заявки")
                arg = "@note " + arg
            from runtime.handler_impl.domains.user_ops import owner_chat

            return put(*vc.studio_screen(payloads, member, business, arg, now_ms, owner_chat(body, effects, env)))
        if op == "brand":
            def discover_site(**kwargs):
                return effects.discover_visual_brand(**_ids(body, env), user_id=member, business_id=business, **kwargs)
            return done(*brand_discovery.brand_screen(history, business, member, arg, discover_site=discover_site))
        if op in SPEND_OPS:
            from runtime.handler_impl.domains.ad_spend_ops import spend_op

            return spend_op(op, arg, body=body, effects=effects, env=env, payloads=payloads, put=put, now_ms=now_ms, facts=facts,
                            event_store=event_store, reread=lambda: es.expand(facts("event_series@v1")))
        if op in {"asset_set", "asset_show", "asset_send"}:  # ev | stage | slot [| kind | media_reference]
            p = _parts(arg, 3)
            ev, stage, slot = p[:3]
            if op == "asset_set":
                if attachment := body.get("attachment"):
                    from runtime.handler_impl.domains.user_ops import store_owner_media, sweep_media

                    es.get_asset(st, ev, stage, slot)
                    if stage not in es.CONTENT_STAGES or len(p) != 3:
                        raise ValueError("подпись к файлу: /event_asset код | этап | место")
                    kept = store_owner_media(body, effects, env, business_id=business or tenant, attachment=attachment)
                    p += [kept["kind"], kept["reference"]]
                    sweep_media(event_store, tenant_id=tenant, business_id=business or tenant)
                if len(p) < 5:
                    raise ValueError("пришлите файл с подписью /event_asset код | этап | место или укажите ссылку: … | image|video | https://…")
                if not _owner_reference(p[4]):
                    raise ValueError("нужен файл с подписью или ссылка https://")
                a, fs = es.set_asset_reference(st, event_id=ev, stage=stage, slot_key=slot, kind=p[3],
                                               media_reference=p[4], source="owner")
                return put(f"🖼 Визуал сохранён (ревизия {a['revision']}).", fs)
            a = es.get_asset(st, ev, stage, slot)
            if op == "asset_show":
                return put("ℹ️ Визуала нет." if a is None else f"🖼 {a['kind']}, ревизия {a['revision']}, источник {a['source']}", [])
            return _asset_send(body, effects, env, done, a, None, _ids(body, env))
        if op == "content_mode":  # ev | stage | text|text_with_image|text_in_image
            ev, stage, mode = _parts(arg, 3)[:3]
            own_clip = any(k[:2] == (ev, stage) and a["kind"] == "video" for k, a in st.assets.items())
            if mode == "text_with_video" and not own_clip and vc.video_generation_mode() != "motion":
                raise ValueError(f"видео выключено: включите {vc.VIDEO_ENV} (только российский провайдер yandexart_motion)")
            ch = es.set_content_mode(ev, stage, mode)
            hint = f"\n/event_visual_prep {ev} | {stage} | m1 | Заголовок | Текст" if mode in {"text_with_image", "text_in_image"} else ""
            return put(f"🧩 Формат сообщения этапа «{stage}»: {mode}{hint}", [ch])
        if op == "stage_visual":  # ev | stage | message_key | title | text
            ev, stage, key, title, text = _parts(arg, 5)[:5]
            gens = vc.gen_replay(payloads)
            brand = [x for x in payloads if str(x.get("step", "")).startswith("brand")]
            res, fs = es.prepare_stage_visual(st, gens, member, business_id=business or tenant, brand_facts=brand, event_id=ev,
                                              stage=stage, message_key=key, event_title=title, message_text=text, now_ms=now_ms)
            if res is None:
                return put("ℹ️ Для этого этапа выбран «только текст»: визуал не нужен.", [])
            active = vc.gen_active(gens, member)
            if not fs and active and active.status != "prepared":
                return put(f"Заявка {active.id} уже активна ({active.status}). Новую не создавал. /gen show", [])
            return put(f"🧾 Заявка {res['receipt_id']} подготовлена. Генерация НЕ запускалась: нужно отдельное "
                       f"подтверждение владельца. Возможны расходы.\n/gen submit {res['receipt_id']}", fs)
        if op == "gen":
            if (arg.partition(" ")[0].casefold() == "receive" and (body.get("channel") or "telegram") != "telegram"
                    and (body["channel"] not in {"vk", "max"} or not business)):
                return done("Выберите бизнес в поддерживаемом канале.")
            def send(**kw):
                return effects.generate_visual_creative(**_ids(body, env), user_id=member, kind="image", **kw)

            def poll(job_id):
                job = _poll_job(effects, body, env, job_id, "image")
                if job["status"] == "succeeded" and not job["asset_ready"]:
                    raise ValueError("Шлюз не подтвердил готовность изображения")
                return job

            def receive(job_id):
                return effects.send_photo(**_ids(body, env), user_id=member, business_id=business or tenant, path="",
                                          visual_job_id=job_id, channel=body.get("channel") or "telegram")

            def claim(fs):
                if (body.get("channel") or "telegram") == "telegram":
                    return put("Подготавливаю изображение…", fs)
                # Record the delivery claim before requesting the supervised native write.
                return effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                    user_id=member, event_type="event_series@v1",
                    payload={"tenant_id": tenant, "user_id": member, "business_id": business, "step": "batch", "facts": fs})

            return _gen_op(arg, vc.gen_replay(payloads), member, now_ms, put, send, poll, receive, claim)
        if op == "adproject":
            return _adproject_op(arg, body=body, effects=effects, env=env, facts=facts, done=done, now_ms=now_ms, put=put)
        return _email_op(op, arg, body=body, effects=effects, env=env, facts=facts, done=done, now_ms=now_ms, put=put)
    except (ValueError, LookupError, es.AssetBindError, RuntimeError) as exc:
        return done(f"⚠️ Не получилось: {exc}")


__all__ = ["MEDIA_OPS", "PUB_OPS", "SPEND_OPS", "media_op", "public_event_op"]
