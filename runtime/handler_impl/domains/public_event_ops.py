"""Public (online) events in the bot: create/publish, register, CRM projection, reminder links.

Ops of event_series@v1. Facts are stored as event_series@v1 tracked payloads (public_events steps are
``pub_*`` / ``channel_*`` and ignored by event_series.replay). CRM writes go only through the executor
effect ``ensure_customer_identity``; reminder links are issued only for CRM-projected registrations.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from application.business_flows import ad_media as am
from application.business_flows import ad_spend_guard as sg
from application.business_flows import event_series as es
from application.business_flows import visual_creatives as vc

OWNER_EVENTS = frozenset({"pub_set_offer", "pub_limits", "pub_message", "pub_send", "pub_create", "pub_list", "pub_live", "pub_target", "pub_schedule", "pub_session_set", "pub_session_remove", "pub_cancel", "pub_cancel_yes"})
PUB_OPS = OWNER_EVENTS | {"pub_offer", "pub_offers", "pub_allow", "pub_revoke", "pub_register", "pub_links", "pub_verify", "pub_room", "pub_leave", "pub_leave_yes"}
# Real ad spend, business retirement and video: every op is owner-only (route flag) and OFF by default (dry run + event).
SPEND_OPS = frozenset({"spend_sync", "spend_prepare", "spend_consent", "spend_launch", "spend_stop", "spend_status", "spend_process",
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
        if op in {"pub_message", "pub_send"}:
            return _campaign(ev, op, target.strip(), payloads, now_ms, effects, env, tenant_id, facts, done, authorized)
        if op == "pub_target":
            if eo.sessions_of(payloads, ev.event_id):
                return done("Укажите комнаты отдельно для каждой сессии.")
            return done("Ссылка обновлена.", pe.set_join_target(b, ev.event_id, target.strip()))
        if op == "pub_live":
            from application.public_site.event_landing_registry import web_funnel
            text, rows = eo.owner_screen(payloads, ev, consent.funnel(payloads, ev.event_id))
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


def _asset_send(body, effects, env, done, asset, caption, ids):
    """Owner preview of a stored visual. The photo effect is executor-owned and a dry run until the flag is on."""
    if asset is None:
        raise ValueError("визуал не найден: /event_asset ev | stage | slot | image | ref")
    if asset["kind"] != "image":
        from urllib.parse import urlsplit
        ref = asset["media_reference"]
        url = urlsplit(ref)
        if (url.scheme == "https" and url.hostname and url.port != 0 and "@" not in url.netloc and "\\" not in ref
                and not any(c.isspace() or ord(c) < 32 for c in ref) and len(ref) <= 2048):
            return done(f"🎬 Предпросмотр видео · ревизия {asset['revision']}\n{ref}")
        return done("ℹ️ Видео хранится как ссылка; отправка видеофайла в чат не подключена (нет исполнителя send_video). "
                    "Создать ролик: /event_video событие | описание.")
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
    return done("🖼 Изображение отправлено.")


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
    target = None if not (to and subject and text) else es_target(conns, cid, to)
    if target is None:
        raise ValueError("формат: /email_test conn_id | кому | тема | текст (подключение должно быть активным)")
    if not env_bool(EMAIL_ENV, False):
        return put(f"🔒 Отправка писем выключена ({EMAIL_ENV}): письмо «{subject}» для {to} записано, но не отправлено.",
                   [{"step": "email_dry_run", "connection_id": cid, "to": to, "subject": subject}])
    out = effects.send_message(**_ids(body, env), user_id=to, text=text, subject=subject, channel="email",
                               business_id=str(body.get("business_id") or body["tenant_id"]))
    sent = not (isinstance(out, dict) and out.get("ok") is False)
    return put("📨 Письмо передано исполнителю." if sent else "⚠️ Письмо не отправлено.",
               [{"step": "email_sent", "connection_id": cid, "to": to, "subject": subject}] if sent else [])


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
        )] if v.kind == "image" and v.source_job_id else []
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
            return put(*vc.studio_screen(payloads, member, business, arg, now_ms))
        if op == "brand":
            def discover_site(**kwargs):
                return effects.discover_visual_brand(**_ids(body, env), user_id=member, business_id=business, **kwargs)
            return done(*brand_discovery.brand_screen(history, business, member, arg, discover_site=discover_site))
        if op in SPEND_OPS:
            return spend_op(op, arg, body=body, effects=effects, env=env, payloads=payloads, put=put, now_ms=now_ms, facts=facts)
        if op in {"asset_set", "asset_show", "asset_send"}:  # ev | stage | slot [| kind | media_reference]
            p = _parts(arg, 3)
            ev, stage, slot = p[:3]
            if op == "asset_set":
                if len(p) < 5:
                    raise ValueError("формат: /event_asset ev | stage | slot | image|video | ссылка_на_файл")
                a, fs = es.set_asset_reference(st, event_id=ev, stage=stage, slot_key=slot, kind=p[3],
                                               media_reference=p[4], source="owner")
                return put(f"🖼 Визуал сохранён (ревизия {a['revision']}).", fs)
            a = es.get_asset(st, ev, stage, slot)
            if op == "asset_show":
                return put("ℹ️ Визуала нет." if a is None else f"🖼 {a['kind']}, ревизия {a['revision']}, источник {a['source']}", [])
            return _asset_send(body, effects, env, done, a, None, _ids(body, env))
        if op == "content_mode":  # ev | stage | text|text_with_image|text_in_image
            ev, stage, mode = _parts(arg, 3)[:3]
            if mode == "text_with_video" and vc.video_generation_mode() != "motion":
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


class _ExecutorAdProvider:
    """AdProviderPort-shaped adapter over the executor effect. Credentials live in the executor transport (env:/vault:
    refs resolved there); nothing here ever sees a token. A dry run maps to ProviderReadError/{"dry_run": True}."""

    def __init__(self, effects: Any, body: dict[str, Any], env: Any, ad_ids: Any = None) -> None:
        self._fx, self._body, self._env, self._ad_ids = effects, body, env, ad_ids or (lambda campaign_id: [])

    def _act(self, action: str, params: dict[str, Any], key: str = "") -> dict[str, Any]:
        return self._fx.ad_provider_action(**_ids(self._body, self._env), user_id=str(self._body["user_id"]), action=action,
                                           params={"business_id": str(self._body.get("business_id") or ""), **params}, idempotency_key=key)

    def _checked(self, out: dict[str, Any]) -> dict[str, Any]:

        if not isinstance(out, dict):
            out = {}
        if out.get("status") == "dry_run":
            raise sg.ProviderReadError("provider_dry_run")
        if not out.get("ok"):
            reason = out.get("error") or (out.get("result") or {}).get("error")
            if out.get("status") in {"unconfigured", "refused"}:  # never retried: nothing was sent
                raise sg.SpendInvariantViolation(str(reason or out.get("status")))
            raise sg.ProviderReadError(str(reason or "provider_error")[:60])
        return dict(out.get("result") or {})

    def refresh(self, bundle: Any) -> dict[str, str]:
        return dict(bundle)

    def read_budget(self, access_token: str, *, campaign_id: str, report_date: str, now: Any) -> Any:

        r = self._checked(self._act("read_budget", {"campaign_id": campaign_id, "report_date": report_date}))
        names = ("external_account_id", "external_campaign_id", "currency", "strategy", "report_date")
        try:
            amounts = {k: r[k] for k in ("available_budget_minor", "spent_today_minor")} | {"minimum_weekly_micros": r.get("minimum_weekly_micros", 0)}
            if any(type(v) is not int or v < 0 for v in amounts.values()):
                raise ValueError("provider_amount_invalid")
            return sg.BudgetReadout(**{k: str(r[k]) for k in names}, **amounts, launch_eligible=r.get("launch_eligible", True) is True)
        except (KeyError, TypeError, ValueError) as exc:
            raise sg.ProviderReadError("provider_readout_invalid") from exc

    def list_campaigns(self) -> list[dict[str, str]]:

        return sg.cabinet_rows(self._checked(self._act("list_campaigns", {})))

    def _mutate(self, action: str, params: dict[str, Any], key: str) -> dict[str, Any]:
        out = self._act(action, params, key)
        return {"dry_run": True, "action": action} if out.get("status") == "dry_run" else self._checked(out)

    def configure_budget(self, access_token: str, *, campaign_id: str, hard_cap_minor: int, daily_cap_minor: int,
                         idempotency_key: str) -> dict[str, Any]:
        return self._mutate("configure_budget", {"campaign_id": campaign_id, "hard_cap_minor": hard_cap_minor,
                                                 "daily_cap_minor": daily_cap_minor}, idempotency_key)

    def moderate_ad(self, access_token: str, *, campaign_id: str, idempotency_key: str) -> dict[str, Any]:
        return self._mutate("moderate_ad", {"campaign_id": campaign_id, "ad_ids": self._ad_ids(campaign_id)}, idempotency_key)

    def suspend_ad(self, access_token: str, *, campaign_id: str, idempotency_key: str) -> dict[str, Any]:
        return self._mutate("suspend_ad", {"campaign_id": campaign_id, "ad_ids": self._ad_ids(campaign_id)}, idempotency_key)


def _spend_process(payloads, provider, tz, now, put, text, pre=()):
    """Run due queue operations (at most 4 per call); every provider mutation is gated by executor flags."""

    recorded: list[dict[str, Any]] = list(pre)
    for _ in range(4):
        fs = sg.process_one_operation([*payloads, *recorded], provider, {"access_token": "executor"}, tz=tz, now=now)
        if not fs:
            break
        recorded += fs
    done_ops = [f for f in recorded if f["step"] == "ad_spend_op_completed"]
    failed = [f for f in recorded if f["step"] == "ad_spend_op_failed"]
    note = ("⏳ Очередь пуста." if not (recorded[len(pre):]) else
            ("🔒 Провайдер в пробном режиме (флаги выключены): ничего не отправлено и не потрачено."
             if any((f.get("evidence") or {}).get("dry_run") for f in done_ops) else
             f"✅ Выполнено операций: {len(done_ops)}." if done_ops and not failed else
             "⚠️ Операция не выполнена: " + ", ".join(sorted({str(f.get("code")) for f in failed})) + ". Ничего не потрачено сверх проверенных лимитов."))
    return put((text + "\n" if text else "") + note, recorded)


def spend_op(op: str, arg: str, *, body: dict[str, Any], effects: Any, env: Any, payloads: list[dict[str, Any]], put: Any,
             now_ms: int, facts: Any = None) -> Any:
    """Owner-only spend / retire / video ops. All OFF by default; DecisionCore decides, only the executor acts."""
    import uuid

    from application.business_flows import ad_proposals as ap
    from application.business_flows import admin as ad
    from application.business_flows import event_consent as ecn
    from application.business_flows import public_events as pe

    now = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
    business_id = str(body.get("business_id") or body["tenant_id"])
    provider = _ExecutorAdProvider(effects, body, env, facts and (lambda campaign_id: ap.published_ad_ids(
        facts("business_admin@v1"), business_id=str(body.get("business_id") or ""), campaign_id=campaign_id)))
    archived = ad.is_archived(payloads)
    auths = sg.authorizations_replay([p for p in payloads if p.get("business_id") == business_id])

    def auth_of(token: str) -> Any:
        base = auths.get(token.strip())
        if base is None:
            raise ValueError("разрешение не найдено: /ad_spend_status")
        return sg.with_status(payloads, base)

    def refuse_if_archived() -> None:
        if archived:
            raise ValueError("бизнес в архиве: расходы на рекламу запрещены (вернуть: /business_restore)")

    def stops(reason: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for a in auths.values():
            out += sg.revoke_consent(payloads, a, actor_member_id=str(body["user_id"]), now=now) if \
                sg.consent_status(payloads, a) in {"launching", "active", "stopping"} else []
        return [{**f, "reason": reason} if f["step"] == "ad_spend_stop_queued" else f for f in out]

    if op == "spend_sync":
        # One read-only executor op: main's P4-2 cabinet refresh (campaigns + statuses + sync time or access
        # error) and P3-38 confirmed spend readouts per active authorization. Both default OFF.
        from config.env_flags import env_bool

        confirmed = env_bool("BAI_CONFIRMED_AD_SPEND_ENABLED", False)
        if not sg.cabinet_refresh_enabled() and not confirmed:
            return put("Чтение рекламного кабинета выключено.", [])
        if not str(body.get("business_id") or "").strip():
            return put("Выберите бизнес для чтения рекламного кабинета.", [])
        out, lines = [], []
        if sg.cabinet_refresh_enabled():
            try:
                rows = provider.list_campaigns()
                out.append(sg.cabinet_fact(business_id=business_id, at=now, rows=rows))
                lines.append(f"🔄 Кабинет обновлён: кампаний {len(rows)}.")
            except (sg.ProviderReadError, sg.SpendInvariantViolation) as exc:
                code = str(getattr(exc, "code", "") or exc)[:60]
                out.append(sg.cabinet_fact(business_id=business_id, at=now, reason=code))
                lines.append("⛔ Не удалось обновить рекламный кабинет.")
        if confirmed:  # P3-38: confirmed ad spend = cabinet readout via the executor provider
            tz, seen, failed = sg.report_timezone(), [], set()
            day = sg.provider_report_date(now, tz)
            for base in auths.values():
                auth = sg.with_status(payloads, base)
                if auth.status not in sg.OBSERVABLE:
                    continue
                try:
                    readout = provider.read_budget("executor", campaign_id=auth.external_campaign_id, report_date=day, now=now)
                    seen.append(sg.observe_spend(auth, readout, decision_id=str(env.decision.decision_id), report_date=day, now=now))
                except (sg.ProviderReadError, sg.SpendInvariantViolation) as exc:
                    failed.add(str(getattr(exc, "code", "") or exc)[:60])
                    out.append(sg.observe_spend(auth, None, decision_id=str(env.decision.decision_id), report_date=day, now=now))
            lines.append((f"📊 Расход из кабинета записан по кампаниям: {len(seen)}." if seen else "ℹ️ Подтверждённых данных из кабинета нет.")
                         + (" Не прочитано: " + ", ".join(sorted(failed)) if failed else ""))
            out += seen
        return put("\n".join(lines), out)
    if op == "spend_status":
        rows = sg.consent_view(payloads, auths.values())
        return put("💳 Разрешения на рекламу:\n" + ("\n".join(
            f"• {r['authorization_id']}: {r['status']}, лимит {r['hard_cap_minor']}/день {r['daily_cap_minor']} {r['currency']}"
            for r in rows) or "Пока нет. Подготовить: /ad_spend_prepare") + ("\n📦 Бизнес в архиве." if archived else ""), [])
    if op == "goal_preview":  # connection | campaign
        conn, camp = _parts(arg, 2)[:2]
        pv = sg.preview_goal_spend(provider, {"access_token": "executor"}, connection_id=conn, campaign_id=camp, now=now,
                                   tz=sg.report_timezone())
        return put(f"🎯 Предпросмотр (ничего не запущено): жёсткий лимит {pv.recommended_hard_cap_minor}, в день "
                   f"{pv.recommended_daily_cap_minor} {pv.currency} (доступно {pv.available_budget_minor}).", [])
    if op == "spend_prepare":  # connection | account | campaign | hard | daily | minutes
        refuse_if_archived()
        conn, acct, camp, hard, daily, mins = _parts(arg, 6)[:6]
        tz = sg.report_timezone()
        auth, fact = sg.prepare_authorization(
            provider, {"access_token": "executor"}, business_id=business_id, connection_id=conn, external_account_id=acct,
            external_campaign_id=camp, hard_cap_minor=int(hard), daily_cap_minor=int(daily),
            expires_at=now + timedelta(minutes=max(1, min(int(mins), 5))), report_date=sg.provider_report_date(now, tz),
            tz=tz, now=now)
        ask = sg.request_consent(payloads, auth, now=now)
        return put(f"💳 Разрешение {auth.authorization_id} подготовлено: до {auth.hard_cap_minor} (в день {auth.daily_cap_minor}) "
                   f"{auth.currency}, действует до {auth.expires_at:%H:%M} UTC. Деньги НЕ потрачены.\n"
                   f"Подтвердить именно эти условия: /ad_spend_consent {auth.authorization_id} | {ask['terms_hash'][:16]}", [fact, ask])
    if op == "spend_consent":  # authorization | terms_hash_prefix
        refuse_if_archived()
        token, prefix = _parts(arg, 2)[:2]
        auth, shown = auth_of(token), next((f for f in payloads if f.get("step") == "ad_spend_consent_requested"
                                            and f.get("authorization_id") == token.strip()), None)
        if shown is None or len(prefix) < 12 or not str(shown["terms_hash"]).startswith(prefix):
            raise ValueError("хэш условий не совпал: подтверждайте ровно показанные условия")
        fact = sg.grant_consent(payloads, auth, expected_terms_hash=shown["terms_hash"],
                                expected_snapshot_hash=shown["snapshot_hash"], receipt_id=str(env.decision.decision_id), now=now)
        return put(f"✅ Согласие записано. Запуск — отдельным шагом: /ad_spend_launch {auth.authorization_id}", [fact])
    if op == "spend_launch":
        refuse_if_archived()
        auth = auth_of(arg)
        fact = sg.launch_or_dry_run(payloads, auth, now=now)
        if fact["step"] == "ad_spend_launch_dry_run":
            return put(sg.launch_message("dry_run"), [fact])
        return _spend_process([*payloads, fact], provider, sg.report_timezone(), now, put,
                              sg.launch_message("queued", sg.op_id(auth.authorization_id, "launch")))
    if op == "spend_stop":  # always allowed, also when archived
        auth = auth_of(arg)
        fs = [] if auth.status in {"stopped", "failed"} else sg.revoke_consent(
            payloads, auth, actor_member_id=str(body["user_id"]), now=now)
        if not fs:
            return put("ℹ️ Разрешение уже отозвано.", [])
        return _spend_process([*payloads, *fs], provider, sg.report_timezone(), now, put, "🛑 Разрешение отозвано.") \
            if any(f["step"] == "ad_spend_stop_queued" for f in fs) else put("🛑 Разрешение отозвано.", fs)
    if op == "spend_process":
        return _spend_process(payloads, provider, sg.report_timezone(), now, put, "")
    if op in {"retire", "retire_confirm", "retire_cancel", "restore"}:
        if op == "retire":
            name = arg.strip() or ad.replay(payloads).settings.get("business_name", "") or business_id
            fact, code = ad.retire_request(payloads, name=name, nonce=uuid.uuid4().hex[:8], now=now)
            return put(ad.retire_confirm_text(name, code), [fact])
        if op == "retire_confirm":
            fact = ad.retire_confirm(payloads, code=arg.strip(), now=now)
            if fact is None:
                return put("ℹ️ Бизнес уже в архиве.", [])
            if fact["step"] == "business_retire_dry_run":
                return put(ad.retire_result_text(ad.retire_status(payloads, now)["name"], dry_run=True), [fact])
            text = ad.retire_result_text(ad.retire_status(payloads, now)["name"], dry_run=False)
            stp = stops("business_archived")
            if not stp:
                return put(text, [fact])
            return _spend_process(payloads, provider, sg.report_timezone(), now, put,
                                  text + "\n🛑 Рекламные разрешения отозваны.", pre=[fact, *stp])
        fact = (ad.retire_cancel if op == "retire_cancel" else ad.business_restore)(payloads, now)
        if fact is None:
            return put("ℹ️ Нечего менять.", [])
        return put("↩️ Закрытие отменено." if op == "retire_cancel" else "📦➡️ Бизнес возвращён из архива, данные целы.", [fact])
    if op == "event_ads":  # slug
        b = pe.replay(payloads)
        ev = pe.by_slug(b, arg.strip())
        url = ecn.registration_url(public_base_url=os.environ.get("PUBLIC_BASE_URL", ""), public_slug=ev.slug, source="ads",
                                   campaign_ref=ev.slug[:40])
        return put(sg.event_promotion_message(ev.title, url), [])
    if op == "video":  # event | description
        refuse_if_archived()
        ev, prompt = _parts(arg, 2)[:2]
        frozen = vc.freeze_video_payload(request=prompt, brand_context=f"событие {ev}", preferred_provider="yandexart_motion")
        key = vc.video_idempotency_key(business_id, frozen)
        if (prior := vc.video_already_requested(payloads, key)) is not None:
            return put(f"ℹ️ Ролик уже заказан (задание {prior['job_id'] or '—'}): повторно не отправляю.", [])

        class _Video(vc.VideoProviderPort):
            def submit(self, *, prompt, aspect_ratio, duration_seconds, preferred_provider, idempotency_key):  # noqa: ANN001
                out = effects.generate_visual_creative(**_ids(body, env), user_id=str(body["user_id"]), kind="video",
                                                       prompt=prompt, aspect_ratio=aspect_ratio, duration_seconds=duration_seconds,
                                                       preferred_provider=preferred_provider, wait_seconds=0)
                job = out.get("job") or {}
                return {"ok": bool(out.get("ok")), "status": str(out.get("status") or job.get("status") or ""),
                        "job_id": str(job.get("id") or ""), "reason": str(out.get("reason") or "")}

        out = vc.create_video_from_frozen_payload(provider_payload_json=frozen, scope_id=business_id, idempotency_key=key,
                                                  provider=_Video())
        fact = vc.video_requested_fact(business_id, frozen, out, now_ms=now_ms)
        return put(f"🔒 Видео выключено ({vc.VIDEO_ENV}): записано как пробный запуск, провайдер не вызывался." if fact["dry_run"]
                   else f"🎬 Ролик заказан (российский провайдер), задание {out.get('job_id') or '—'}.", [fact])
    raise ValueError("unknown op")

__all__ = ["MEDIA_OPS", "PUB_OPS", "SPEND_OPS", "media_op", "public_event_op", "spend_op"]
