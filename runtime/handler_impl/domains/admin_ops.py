from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from contracts.action_budget import ADMIN_ANALYTICS_ROUTES
from core.admin import read_model
from core.policies.offer_outcome_emit_policy import SCHEDULED_INTERNAL_ONLY
from execution.verification.evidence_types import delivery_evidence as _delivery_evidence
from runtime.handler_impl.core.payloads import optional_dict, optional_str, require_mapping, required_str
from runtime.handlers.delivery_contract import delivery_kwargs
from runtime.tenancy import normalize_tenant_id


def _card_outcome(*, delivery: Any, ok: bool, card: dict[str, Any] | None = None, reason: str = "") -> dict[str, Any]:
    evidence = _delivery_evidence(delivery)
    delivery_ok = bool(delivery.get("ok")) if isinstance(delivery, Mapping) else bool(delivery)
    verified = bool(ok and delivery_ok and evidence)
    return { "ok": verified, "status": "verified" if verified else ("blocked" if reason == "invalid_request" else "failed"),
        "reason": str(reason),
        "card": dict(card or {}),
        "delivery": delivery,
        "router_evidence": evidence if verified else None,
    }


def _role_business_scope(payload, *, event_store) -> tuple[dict[str, str], dict[str, Any] | None]:
    """P5-5: optional business_id binds the role to ONE active Organization of the tenant (canonical list).
    Admin stays tenant-wide; flag off -> business-scoped grants are rejected (pre-P5 contract)."""
    from application.organization.registry import active_businesses
    from core.admin.roles_read_model import business_role_bindings_enabled

    business = str(payload.get("business_id") or "").strip()
    if not business:
        return {}, None
    reject = lambda reason: ({}, {"ok": False, "status": "rejected", "reason": reason})  # noqa: E731
    if not business_role_bindings_enabled():
        return reject("business_role_bindings_disabled")
    if str(payload.get("role") or "").strip().lower() == "admin":
        return reject("admin_role_is_tenant_wide")
    if event_store is None or business not in dict(active_businesses(event_store, tenant_id=required_str(payload, "tenant_id"))):
        return reject("business_not_active_organization")
    return {"business_id": business}, None


def handle_admin_set_role(payload, effects, env, *, event_store=None):
    payload = require_mapping(payload)
    scope, rejected = _role_business_scope(payload, event_store=event_store)
    if rejected:
        return rejected
    return effects.admin_set_role(
        **scope,
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        admin_id=required_str(payload, "admin_id"),
        target_user_id=required_str(payload, "target_user_id"),
        role=required_str(payload, "role"),
        enabled=bool(payload.get("enabled", True)),
        notify_text=optional_str(payload, "notify_text"),
        notify_reply_markup=optional_dict(payload, "notify_reply_markup"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        **delivery_kwargs(payload),
    )


def handle_admin_set_perm(payload, effects, env):
    payload = require_mapping(payload)
    return effects.admin_set_perm( decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        admin_id=required_str(payload, "admin_id"),
        target_user_id=required_str(payload, "target_user_id"),
        perm=required_str(payload, "perm"),
        enabled=bool(payload.get("enabled", True)),
        notify_text=optional_str(payload, "notify_text"),
        notify_reply_markup=optional_dict(payload, "notify_reply_markup"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        **delivery_kwargs(payload),
    )


def handle_set_marketing_copy(payload, effects, env):
    payload = require_mapping(payload)
    return effects.set_marketing_copy( decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        admin_id=required_str(payload, "admin_id"),
        step_key=required_str(payload, "step_key"),
        variant_a=required_str(payload, "variant_a"),
        variant_b=required_str(payload, "variant_b"),
        notify_text=optional_str(payload, "notify_text"),
        notify_reply_markup=optional_dict(payload, "notify_reply_markup"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        **delivery_kwargs(payload),
    )


def _tenant_id(payload: dict, env) -> str:
    decision = getattr(env, "decision", None)
    candidates = ( payload.get("tenant_id"), getattr(decision, "tenant_id", None) if decision is not None else None,
        getattr(env, "tenant_id", None),
    )
    for candidate in candidates:
        tenant_id = normalize_tenant_id(candidate)
        if tenant_id:
            return tenant_id
    return ""


def handle_admin_user_card(payload, effects, env, *, event_store):
    body = require_mapping(payload or {})
    tenant_id = _tenant_id(body, env)
    product_id = optional_str(body, "product_id")
    admin_id = optional_str(body, "admin_id") or ""
    target = optional_str(body, "target_user_id") or ""
    if not tenant_id or not admin_id or not target:
        delivery = effects.send_message( decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
            tenant_id=tenant_id,
            user_id=admin_id or "system",
            text="Некорректный запрос: не указан бизнес, администратор или пользователь.",
            reply_markup=None,
            **delivery_kwargs(body),
        )
        return _card_outcome(delivery=delivery, ok=False, reason="invalid_request")

    try:
        from core.entitlements.read_model import compute_entitlements
        from core.payments.read_model import latest_payment_status
        from core.users.read_model import mood_last, selected_tariff, user_settings

        payment = latest_payment_status( event_store=event_store, tenant_id=tenant_id, product_id=product_id, user_id=target, )
        entitlements = compute_entitlements( event_store=event_store, tenant_id=tenant_id, product_id=product_id, user_id=target, )
        settings = user_settings( event_store, tenant_id=tenant_id, user_id=target, )
        tariff = selected_tariff( event_store, tenant_id=tenant_id, product_id=product_id, user_id=target, )
        moods = mood_last( event_store, tenant_id=tenant_id, user_id=target, limit=5, )
        access = "полный" if bool(entitlements.get("full_access")) else "базовый"
        payment_status = str(payment.get("status") or "none")
        city = str(settings.get("city") or "-")
        tariff_title = str((tariff or {}).get("title") or (tariff or {}).get("tariff") or "-")
        mood_line = "-"
        if moods:
            latest_mood = moods[-1]
            mood_note = str(latest_mood.get("note") or "").strip().replace("\n", " ")[:80]
            mood_line = f"{latest_mood.get('score')}/10" + (f" — {mood_note}" if mood_note else "")
        scope_line = ( f"Продукт: {product_id}\n" if product_id
            else "Продукты с доступом: " + ", ".join(entitlements.get("product_ids") or []) + "\n"
        )
        card = { "tenant_id": tenant_id, "product_id": product_id, "target_user_id": target, "access": access,
            "payment_status": payment_status,
            "city": city,
            "tariff": tariff_title,
            "mood": mood_line,
        }
        text = ( "🔎 Карточка пользователя\n\n" f"Бизнес: {tenant_id}\n" f"{scope_line}" f"ID: {target}\n" f"Доступ: {access}\n"
            f"Оплата: {payment_status}\n"
            f"Город: {city}\n"
            f"Тариф (выбор): {tariff_title}\n"
            f"Последнее состояние: {mood_line}\n"
        )
    except Exception as exc:
        product_line = f"\nПродукт: {product_id}" if product_id else ""
        delivery = effects.send_message( decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
            tenant_id=tenant_id,
            user_id=admin_id,
            text=f"🔎 Карточка пользователя\n\nБизнес: {tenant_id}{product_line}\nID: {target}\n(не удалось собрать данные)",
            reply_markup=None,
            track_event_type="admin_user_card_failed@v1",
            track_payload={ "tenant_id": tenant_id, "product_id": product_id or "", "target_user_id": target,
                "error": exc.__class__.__name__,
            },
            **delivery_kwargs(body),
        )
        return _card_outcome(delivery=delivery, ok=False, reason="read_model_failure")

    delivery = effects.send_message( decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id, tenant_id=tenant_id,
        user_id=admin_id,
        text=text,
        reply_markup=None,
        track_event_type="admin_user_card@v1",
        track_payload={ "tenant_id": tenant_id, "product_id": product_id or "", "target_user_id": target, "status": "ok", },
        **delivery_kwargs(body),
    )
    return _card_outcome(delivery=delivery, ok=True, card=card)


def render_admin_analytics(*, event_store, tenant_id: str, route: str, now_ms: int | None = None,
                           business_id: str = "") -> str:
    if route not in ADMIN_ANALYTICS_ROUTES:
        raise ValueError("unsupported_admin_analytics_route")
    if not tenant_id or tenant_id == "unknown":
        raise ValueError("admin_analytics_tenant_required")

    if route == "admin:kpi":  # P1-30: ClientPlatform owner KPIs (business facts scoped to this business)
        from core.admin.read_models.traffic import business_kpi_summary

        k = business_kpi_summary(event_store, tenant_id=tenant_id, business_id=str(business_id or ""), now_ms=now_ms)
        import time

        from application.organization.registry import business_timezone
        from config.env_flags import env_csv
        from core.admin.roles_read_model import team_roles_snapshot
        from crm.customer_registry import CustomerRegistry

        people = CustomerRegistry.activity(event_store, tenant_id=tenant_id, business_id=str(business_id), now_ms=now_ms or int(time.time() * 1000),
                                           timezone=business_timezone(event_store, tenant_id=tenant_id, business_id=str(business_id)) or "Europe/Moscow",
                                           staff_telegram_ids=[*team_roles_snapshot(event_store, tenant_id=tenant_id), *env_csv("ADMIN_USER_IDS")]) if business_id else None
        crm = ("" if people is None else f"\n\n👥 Клиентов: {people['total']}, новых сегодня {people['new_today']}, за 7 дней {people['new_7d']}, "
               f"писали сегодня {people['active_today']}" + "".join(f"\n  • {c}: {n}" for c, n in people["by_channel"].items()))
        return ("📊 Показатели бизнеса (30 дней)\n\n" f"🧲 Лиды: {k['leads']}\n" f"💬 Обращения клиентов: {k['inquiries']}\n"
                f"🧾 Сделки и заказы: {k['orders']}\n" f"💳 Оплаты: {k['payments']}\n"
                f"💸 Расходы (записи): {k['expenses']}\n" f"🤖 Действия ИИ: {k['ai_actions']}" + crm)

    if route == "admin:segments":
        s = read_model.segments_summary(event_store, tenant_id=tenant_id, days=30, now_ms=now_ms)
        return ( "🧲 Сегменты (30д/7д)\n\n" f"Новые сегодня: {s['new_users']}\n" f"Активные 7д: {s['active_users_7d']}\n"
            f"Плательщики 30д: {s['payers_30d']}\n"
            f"Доступ выдан 30д: {s['granted_30d']}"
        )
    if route == "admin:ab":
        s = read_model.ab_offers_summary(event_store, tenant_id=tenant_id, days=30, now_ms=now_ms)
        return ( "🧪 A/B-тесты предложений (30д)\n\n" f"Сгенерировано вариантов: {s['variants_set']}\n"
            f"Выбрано вариантов: {s['variants_chosen']}"
        )
    if route == "admin:giftshare":
        s = read_model.giftshare_summary(event_store, tenant_id=tenant_id, days=30, now_ms=now_ms)
        return ( "🎁 Подарки и рекомендации (30д)\n\n" f"Переходы по приглашениям: {s['share_clicked']}\n"
            f"Отправлено подарков: {s['gift_sent']}"
        )

    s = read_model.funnel2_report(event_store, tenant_id=tenant_id, days=7, now_ms=now_ms)
    counts, rates = s["counts"], s["rates_pct_from_view"]
    lines = ["🧲 Воронка 2.0 (7 дней)", ""]
    for key, label in ( ("tariffs_viewed", "Просмотр тарифов"), ("tariff_selected", "Выбор тарифа"), ("payment_created", "Создание оплаты"),
        ("payment_captured", "Оплата успешна"),
        ("access_granted", "Доступ выдан"),
        ("audio_sent", "Первая отправка"),
    ):
        ratio = 100 if key == "tariffs_viewed" else rates.get(key, 0)
        lines.append(f"{label}: {counts.get(key, 0)} ({ratio}%)")
    return "\n".join(lines)


def member_businesses(event_store, *, tenant_id: str, actor: str) -> dict[str, str]:
    """Active Organizations of the tenant this actor may work in (P5-5 role bindings over admin_role_set;
    tenant owners keep all). The one access list for every business-scoped gate (sales, bookings)."""
    from application.organization.registry import active_businesses
    from core.admin.roles_read_model import allowed_businesses, platform_admin

    return allowed_businesses(event_store, tenant_id=tenant_id, user_id=actor, is_platform_admin=platform_admin(actor),
                              active=dict(active_businesses(event_store, tenant_id=tenant_id)))


def _crm_lead_work(body, effects, env, *, event_store, lead_idempotency_path, op, arg, send):
    """D1: canonical LeadRegistry work (take/assign/note/stage/next contact) after DecisionCore.

    Default-OFF (BAI_LEAD_WORK_ENABLED); this executor op is the registry's only caller.
    Web callers (channel=web) get a structured result, Telegram callers a short reply.
    """
    from pathlib import Path

    from application.lead.registry import LeadRegistry, parse_lead_work
    from config.env_flags import env_bool
    from core.admin import roles_read_model as rr
    from reliability.idempotency_store import JsonlIdempotencyStore

    tenant_id, actor = required_str(body, "tenant_id"), required_str(body, "user_id")
    business_id = str(body.get("business_id") or "").strip()

    def result(ok, reason="", lead=None):
        if str(body.get("channel") or "") == "web":
            return {"ok": bool(ok), "status": "ok" if ok else "rejected", "reason": reason, "lead": lead or {}}
        text = "✅ Лид обновлён" if ok else f"⚠️ Не получилось: {reason}"
        return send(body, effects, env, text=text, event_type=None, event_payload=None, ok=bool(ok), reason=reason)

    if not env_bool("BAI_LEAD_WORK_ENABLED", False):
        return result(False, "lead_work_disabled")
    if not business_id or not lead_idempotency_path:
        return result(False, "business_scope_required")
    members = set(rr.team_roles_snapshot(event_store, tenant_id=tenant_id)) | {actor}
    try:
        lead_id, change = parse_lead_work(op, arg, actor=actor, members=members)
        registry = LeadRegistry(event_store=event_store, idempotency_store=JsonlIdempotencyStore(Path(lead_idempotency_path)))
        lead = registry.record_work(tenant_id=tenant_id, business_id=business_id, lead_id=lead_id, actor_id=actor,
                                    idempotency_key=f"lead-work:{env.decision.decision_id}",
                                    event_metadata={"decision_id": str(env.decision.decision_id)}, **change)
    except LookupError:
        return result(False, "lead_not_found")
    except (ValueError, RuntimeError) as exc:
        return result(False, str(exc)[:120] or "lead_work_rejected")
    return result(True, lead={"lead_id": lead.lead_id, "sales_stage": lead.status, "assignee": lead.assignee,
                              "next_contact_at_ms": lead.next_contact_at_ms, "updated_at_ms": lead.updated_at_ms})


def _direct_ad_op(body, effects, env, drafts, approvals, op, arg, context=lambda: ([], [])):
    """Route cabinet reads and writes through the existing guarded ads runtime."""
    from application.business_flows import ad_proposals as ap
    from application.business_flows.projection import stable_id

    business = str(body.get("business_id") or "").strip()
    if not business:
        return "Выберите бизнес: кабинет Директа привязан к конкретному бизнесу.", None

    def act(action, params, key=""):
        return dict(effects.ad_provider_action(
            decision_id=str(env.decision.decision_id), correlation_id=str(env.decision.correlation_id),
            tenant_id=str(body["tenant_id"]), user_id=str(body["user_id"]), action=action,
            params={"business_id": business, **params}, idempotency_key=key) or {})

    def read(action, params, key=""):
        out = act(action, params, key)
        if out.get("status") == "dry_run":
            raise LookupError("провайдер рекламы в режиме без сети (BAI_AD_SPEND_PROVIDER_ENABLED выключен)")
        if not out.get("ok") or not (out.get("result") or {}).get("ok"):
            raise LookupError(f"нет доступа к кабинету: {(out.get('result') or {}).get('error') or out.get('error') or out.get('status')}")
        return dict(out["result"])

    try:
        if op == "ad_targets":  # "" -> campaigns ; "account | campaign_id" -> its ad groups
            parts = [x.strip() for x in arg.split("|")] if arg.strip() else []
            if not parts:
                rows = read("list_campaigns", {})["campaigns"]
                return ("🗂 Кампании кабинета:\n" + "\n".join(f"• {r['account_id']} | {r['campaign_id']} — {r['name']} ({r['state']}/{r['status']})"
                                                         for r in rows) + "\nГруппы: /ad_targets логин | ID кампании",
                        {"step": "ad_cabinet_campaigns", "business_id": business, "campaigns": rows})
            if len(parts) != 2 or not parts[1].isdecimal():
                raise ValueError("формат: /ad_targets логин | ID кампании")
            groups = read("list_ad_groups", {"account_id": parts[0], "campaign_id": parts[1]})["ad_groups"]
            return ("🗂 Группы кампании:\n" + "\n".join(f"• {g['ad_group_id']} — {g['name']} ({g['status']})" for g in groups)
                    + "\nВыбрать: /ad_target N | логин | ID кампании | ID группы",
                    {"step": "ad_cabinet_groups", "business_id": business, "account_id": parts[0], "campaign_id": parts[1], "ad_groups": groups})
        if op == "ad_campaign":
            from datetime import UTC, datetime, timedelta
            request = ap.campaign_request(arg, business_id=business, start_date=(datetime.now(UTC) + timedelta(hours=3)).date().isoformat())
            made = read("create_campaign", request, key=stable_id("adcamp", business, request["account_id"], request["name"]))
            where = f"{made['account_id']} | {made['campaign_id']} | {made['ad_group_id']}"
            return (f"🗂 Кампания «{made['name']}» готова. Показы выключены, деньги не тратятся.\nВыбрать: /ad_target N | {where}",
                    {"step": "ad_managed_campaign", "business_id": business, **{k: made[k] for k in ("account_id", "campaign_id", "ad_group_id", "name")}})
        if op == "ad_target":
            parts = [x.strip() for x in arg.split("|")]
            groups = read("list_ad_groups", {"account_id": parts[1], "campaign_id": parts[2]})["ad_groups"] if len(parts) == 4 and parts[2].isdecimal() else []
            return "🎯 Кампания и группа выбраны и подтверждены кабинетом.", ap.target_fact(drafts, arg, groups)
        if op == "ad_report":  # [7|30] days of real cabinet numbers
            from datetime import UTC, datetime, timedelta

            from application.business_flows import ad_analytics as aa

            managed, leads = context()
            plan = aa.report_plan(drafts, managed)

            def cabinet(account, by, ids, start, end, currency_campaign):
                return read("performance_report", {"account_id": account, "by": by, "ids": ids, "date_from": start, "date_to": end,
                                                   "currency_campaign_id": currency_campaign})
            days = int(arg) if arg in {"7", "30"} else 30
            return aa.cabinet_report(plan, leads, cabinet, days=days, today=(datetime.now(UTC) + timedelta(hours=3)).date()), None
        if op == "ad_video":  # КОД | sha256 (staged clip) -> upload; repeat /ad_video КОД -> attach once converted
            ref, sha = ([x.strip() for x in arg.split("|")] + [""])[:2]
            d, video = ap.by_ref(drafts, ref), None
            if d.target is None:
                raise ValueError("сначала выберите кампанию и группу: /ad_target")
            video = d.video if d.video and d.video["sha256"] and sha in {"", d.video["sha256"]} else None
            if video is None:
                if not sha:
                    raise ValueError("формат: /ad_video КОД | sha256 загруженного ролика")
                video = {"sha256": sha, "account_id": d.target["account_id"],
                         **read("upload_video", {"account_id": d.target["account_id"], "sha256": sha}, key=f"advid:{sha}")}
            fact = {"step": "ad_video_checked", "draft_id": d.draft_id, **{k: str(video.get(k) or "") for k in ("sha256", "account_id", "video_id", "creative_id")}}
            ad_id = str((d.publication or {}).get("provider_object_id") or "")
            if not ad_id:
                return "🎬 Ролик загружен в кабинет. После публикации объявления повторите /ad_video " + d.draft_id, fact
            res = read("attach_video", {**{k: d.target[k] for k in ("account_id", "campaign_id")}, "ad_id": ad_id, "video_id": fact["video_id"],
                                        "creative_id": fact["creative_id"]}, key=stable_id("advideo", d.draft_id, fact["video_id"]))
            fact |= {"creative_id": str(res.get("creative_id") or ""), "attached": res["attached"] is True}
            return ("🎬 Ролик прикреплён к объявлению, кабинет подтвердил." if fact["attached"] else
                    f"⏳ Яндекс ещё обрабатывает ролик. Повторите /ad_video {d.draft_id}"), fact
        if op == "ad_creative":  # N | sha256 | content_type (staged by the owner's upload)
            ref, sha, ctype = ([x.strip() for x in arg.split("|")] + ["", ""])[:3]
            d = ap.by_ref(drafts, ref)
            if d.target is None:
                raise ValueError("сначала выберите кампанию и группу: /ad_target")
            res = read("upload_image", {"account_id": d.target["account_id"], "sha256": sha}, key=f"adimg:{sha}")
            return "🖼 Изображение загружено в кабинет и подтверждено чтением.", ap.creative_fact(d, res, ctype)
        d = ap.by_ref(drafts, arg)
        key = stable_id("adpub", d.draft_id, d.approval_id)
        if op == "ad_publish":
            text, ch = ap.publish_decision(d, approvals, production_ready=True)  # per-connection readiness: gateway
            if not ch or ch.get("step") != "ad_publish_authorized":
                return text, ch
            text, pub = ap.publication_outcome(act("publish_ad", ap.publication_params(d, approvals, business_id=business), key))
            if pub["status"] in {"verified", "pending"}:  # the ad exists under this reservation
                return text, {**ch, "publication": pub}
            return text, {"step": "ad_publication_checked", "draft_id": d.draft_id, "publication": pub}
        oid = str((d.publication or {}).get("provider_object_id") or "")
        if not oid:
            return "Объявление ещё не создано в кабинете.", None
        res = dict(act("ad_status", {**ap.publication_params(d, approvals, business_id=business), "object_id": oid}, key).get("result") or {})
        pub = {"status": "verified" if res.get("verified") else str(res.get("status") or res.get("error") or "pending")[:40], "provider_object_id": oid}
        return f"📡 Статус в кабинете: {pub['status']}.", {"step": "ad_publication_checked", "draft_id": d.draft_id, "publication": pub}
    except (ValueError, LookupError, KeyError) as exc:
        return f"⚠️ {exc}", None


def _tz_scope(body, event_store, idempotency_path, env):
    """P5-3: business_timezone() and, when canonical, the ONE timezone writer (Organization)."""
    from application.organization import registry as orgr

    tenant_id, business_id = str(body["tenant_id"]), str(body.get("business_id") or "").strip()
    tz = orgr.business_timezone(event_store, tenant_id=tenant_id, business_id=business_id)
    if not orgr.business_timezone_canonical():
        return {"tz": tz}

    def write(value):
        if not business_id or not idempotency_path:
            raise ValueError("выберите бизнес: часовой пояс хранится в карточке организации")
        from pathlib import Path

        from reliability.idempotency_store import JsonlIdempotencyStore

        reg = orgr.OrganizationRegistry(event_store=event_store, idempotency_store=JsonlIdempotencyStore(Path(idempotency_path)))
        orgr.migrate_business_timezone(reg, event_store, tenant_id=tenant_id, business_id=business_id)  # one-time
        orgr.set_business_timezone(reg, tenant_id=tenant_id, business_id=business_id, timezone_name=value,
                                   idempotency_key=f"tg-tz:{env.decision.decision_id}",
                                   event_metadata={"actor_id": str(body.get("user_id") or ""), "decision_id": str(env.decision.decision_id)})
    return {"tz": tz, "tz_write": write}


def _ads(body, done, st, op, arg, facts_, sl_replay=None, effects=None, env=None, flows=None):
    """Governed ad proposals (moved from business_catalog_ops next to _direct_ad_op, line cap): drafts, exact-cap consent via approvals, publish gated by connector truth."""
    from application.business_flows import ad_proposals as ap
    from interfaces.ads.registry import CONNECTORS
    from runtime.handler_impl.domains.business_catalog_ops import _creatives_text, _trials
    from runtime.platform.config.env_flags import env_str
    business = str(body.get("business_id") or "")
    drafts = ap.replay(facts_, business_id=business)
    if business and op in {"ad_consent", "ad_edit", "ad_stats", "ad_target", "ad_creative", "ad_video", "ad_status", "ad_publish"} and arg.partition("|")[0].strip() not in drafts:
        raise ValueError("укажите код черновика из /ads")
    if op == "ad_draft":
        ch = ap.draft(arg, business_id=business)
        return done(
            f"📝 Черновик рекламы: {ch['draft_id']}. Дальше: /ad_consent {ch['draft_id']} | 5000 RUB", None if ch["draft_id"] in drafts else ch
        )
    if op == "ad_consent":
        floor = int(env_str("BUSINESAIOS_AD_MIN_WEEKLY_MINOR", "30000") or 30000)
        ch = ap.consent(drafts, arg, min_weekly_minor=floor)
        return done("🧾 Запрошено согласие владельца на кап. Решение: /approvals → /approve N", ch)
    if op == "ad_edit":
        ch = ap.edit_copy(drafts, arg)
        return done("✏️ Текст рекламы обновлён." if ch else "Без изменений.", ch)
    from application.business_flows import ad_analytics as aa
    from runtime.ads.connector_wiring import per_connection_readiness_enabled

    managed = [p for p in ap.business_facts(facts_, business) if p.get("step") == "ad_managed_campaign"]
    if (op in {"ad_targets", "ad_campaign", "ad_target", "ad_creative", "ad_video", "ad_report", "ad_status", "ad_publish"} and per_connection_readiness_enabled()
            and effects is not None and (op != "ad_report" or aa.report_plan(drafts, managed))):  # P4-1: Direct per-connection path in this same executor op
        return done(*_direct_ad_op(body, effects, env, drafts, st.approvals, op, arg, lambda: (managed, list(sl_replay().leads.values()))))
    if op in {"ad_stats", "ad_report"}:
        if op == "ad_stats":
            return done("📈 Статистика записана. /ad_report", aa.record(drafts, arg))
        leads = list(sl_replay().leads.values())
        return done(aa.report(drafts, aa.replay(ap.business_facts(facts_, business)), leads, scoped=bool(business)))
    if op == "ad_creatives":  # advisory only: never changes provider budget/allocation
        return done(_creatives_text(arg))
    if op.startswith("ad_trial"):
        return done(*_trials(op, arg, ap.business_facts(facts_, business), flows))
    if op == "ad_publish":
        truth = CONNECTORS["yandex_direct"]
        ready = bool(truth["production_ready"]) and bool(truth["requires_human_approval"])
        text, ch = ap.publish_decision(ap.by_ref(drafts, arg), st.approvals, production_ready=ready)
        return done(text, ch)
    return done(ap.list_text(drafts, st.approvals, scoped=bool(business)))


# --- P5-7: bookings@v1 in one trusted business (same stored selection key as main's sales gate). ---
SALES_BUSINESS_KEY = "sales:business"  # executor-written selection (main's handle_sales_pipeline uses the same key)
BOOKING_CUSTOMER_OPS = frozenset({"offers_on", "offers_off", "list", "book", "mine", "cancel", "home", "link_channels", "channel_verify", "promo_open", "promo_book", "programs_list", "program_detail", "program_complete", "orders_list"})


def _pick_business(send, allowed: dict[str, str], text: str, reason: str):
    """Ambiguous scope -> buttons with the allowed businesses (main's sales:biz:<id> selection callback)."""
    rows = [[{"text": f"🏢 {name}"[:60], "callback_data": f"sales:biz:{bid}"[:64]}] for bid, name in list(allowed.items())[:20]]
    return send(text=text if rows else "Нет подключённых бизнесов: создайте бизнес в веб-кабинете.", ok=False,
                reason=reason if rows else "no_active_business", reply_markup={"inline_keyboard": rows} if rows else None)


def quiet_outcome(body, effects, env, event_type, fact, *, ok, reason):
    """A scheduled run reports through facts; the owner is not messaged every minute (a spend stop is).

    The customer deliveries of the run are its external evidence; without any, the outcome claims nothing external."""
    if event_type:
        saved = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
            user_id=body["user_id"], event_type=event_type, payload={**fact, "tenant_id": body["tenant_id"], "user_id": body["user_id"],
                                                                     "business_id": str(body.get("business_id") or "")})
        ok = ok and bool((saved or {}).get("ok"))
    if attempts := body.get("_scheduled_deliveries"):
        proven = [x for x in attempts if x.get("ok")]
        return proven[0] if proven and ok else {"ok": False, "status": "failed", "reason": reason or "scheduled_delivery_unconfirmed"}
    return {"ok": ok, "status": SCHEDULED_INTERNAL_ONLY if ok else "failed", "reason": reason}


def attribute_legacy_lead(body, event_store, tenant_id, business_id, arg, send):
    """Explicit tenant-owner migration of one unscoped legacy lead into the selected business."""
    from application.business_flows.projection import (
        LEGACY_ATTRIBUTED,
        legacy_attribution,
        legacy_quarantine,
        legacy_quarantine_enabled,
    )
    from application.business_flows.projection import flow_payloads as sales_payloads
    from application.organization.registry import active_businesses
    from core.admin.roles_read_model import tenant_owner

    def say(text):
        return send(text=text, event_type=None, event_payload=None)

    if not legacy_quarantine_enabled() or not business_id:
        return say("Миграция лидов отключена или бизнес не выбран.")
    if not tenant_owner(event_store, tenant_id=tenant_id, user_id=str(body.get("user_id") or "")):  # P5-6
        return say("Миграцию лидов выполняет только владелец аккаунта.")
    if business_id not in active_businesses(event_store, tenant_id=tenant_id):
        return say("Недоступный бизнес.")
    lead = arg.removeprefix("claim:") if arg.startswith("claim:") else ""
    raw = sales_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1")
    attributions = legacy_attribution(raw)
    if lead in attributions:
        return say("Лид уже привязан к бизнесу; повторная миграция не выполняется.")
    candidates = {row["lead_id"] for row in legacy_quarantine(raw)}
    if not lead or lead not in candidates:
        return say("Нет такого непривязанного лида.")
    # Existing signed decision/executor event is the migration authority.
    # Never rewrite or duplicate old events.
    fact = {"step": LEGACY_ATTRIBUTED, "lead_id": lead, "business_id": business_id,
            "actor_id": str(body.get("user_id") or "")}
    return send(text="✅ Лид привязан к выбранному бизнесу.", event_type="sales_pipeline@v1", event_payload=fact)


def _bookings_business_gate(body, effects, env, *, event_store, op, send):
    """P5-7: bookings@v1 runs in one trusted business. Owner ops: verified ingress or the executor-stored
    selection, checked against member_businesses (P5-5); customer ops: verified ingress only, or the tenant's
    single business. Ambiguous -> ask to pick; never the tenant-wide schedule. Flag off -> None (unchanged)."""
    from application.business_flows.projection import bookings_business_scope_required
    from application.organization.registry import active_businesses

    tenant_id, actor = required_str(body, "tenant_id"), required_str(body, "user_id")
    # Selected owner analytics may expose customer and revenue aggregates.
    # Do not let the staged legacy booking flag widen that read boundary.
    if not bookings_business_scope_required() and not (
            op in {"journey", "home_owner"} and active_businesses(event_store, tenant_id=tenant_id)):
        return None
    business = str(body.get("business_id") or "").strip()
    if op in BOOKING_CUSTOMER_OPS:
        active = dict(active_businesses(event_store, tenant_id=tenant_id))
        if not business and len(active) == 1:
            business = body["business_id"] = next(iter(active))
        if business in active:
            return None
        names = ", ".join(list(active.values())[:10]) or "нет"
        return send(text=f"Выберите бизнес: откройте запись по ссылке или в боте нужного бизнеса ({names}).", ok=False,
                    reason="business_selection_required" if not business else "business_not_allowed")
    allowed = member_businesses(event_store, tenant_id=tenant_id, actor=actor)
    if not business and len(allowed) == 1:  # unambiguous: select it and continue
        business = body["business_id"] = next(iter(allowed))
        effects.set_user_setting(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id,
                                 tenant_id=tenant_id, user_id=actor, key=SALES_BUSINESS_KEY, value={"business_id": business})
    if not business:
        return _pick_business(send, allowed, "Выберите бизнес для раздела «Записи»:", "business_selection_required")
    return None if business in allowed else _pick_business(send, allowed, "⚠️ Нет доступа к этому бизнесу. Выберите:", "business_not_allowed")


def _bookings_quarantine_note(raw, unscoped: bool, *, tenant_id, actor, event_store) -> str:
    """P5-7: legacy bookings without a business are hidden from every business; only tenant owners see the count."""
    from application.business_flows.projection import bookings_quarantine
    from core.admin.roles_read_model import tenant_owner

    legacy = [] if unscoped else bookings_quarantine(raw)
    return f"\n🗄 Старых слотов без бизнеса в карантине: {len(legacy)}" if legacy and tenant_owner(event_store, tenant_id=tenant_id, user_id=actor) else ""


def _external_products(done, op, arg, facts_, *, tenant_id, body, now_ms, vault=None, effects=None, env=None):
    """External product connectors (external_products.py); facts carry secret refs only."""

    from datetime import UTC, datetime

    from application.business_flows import external_products as xp
    from runtime.execution.context import current_execution_business_id
    from runtime.integration.external_product_secrets import resolve_secret_ref

    business_id = current_execution_business_id()
    st = xp.replay(facts_, business_id=business_id)
    deliver = done

    def done(text, change=None, markup=None):
        if change is not None and business_id:
            change = {**change, "business_id": business_id}
        return deliver(text, change, markup) if markup else deliver(text, change)
    parts = arg.split()

    def secret(cid):
        c = st.connectors.get(cid)
        return c and resolve_secret_ref(c.secret_ref, tenant_id=tenant_id, connector_id=cid, vault=vault)

    def need(n, usage):
        if len(parts) < n:
            raise ValueError(usage)
        return parts

    if op == "xp_uiii_status" and parts:
        c = st.connectors.get(parts[0])
        text, change = xp.manage_uiii(st, tenant_id=tenant_id, op=op, parts=parts)
        cid = c.connector_id
        rows = [[{"text": "Обновить статус", "callback_data": f"xp:status:{cid}"}],
                [{"text": "Отключить" if c.status == "active" else "Активировать",
                  "callback_data": f"xp:{'disable' if c.status == 'active' else 'activate'}:{cid}"}],
                [{"text": "Настроить ключи и права", "callback_data": f"xp:help:{cid}"}],
                [{"text": "Все поставщики", "callback_data": "xp:list"}]]
        return done(text, change, {"inline_keyboard": rows})
    if op.startswith("xp_uiii_"):
        text, change = xp.manage_uiii(st, tenant_id=tenant_id, op=op, parts=parts)
        return done(text, change)
    if op == "xp_list":
        buttons = [[{"text": c.display_name[:60], "callback_data": f"xp:status:{c.connector_id}"}]
                   for c in st.connectors.values() if c.product_key == "uiii" and c.business_id][:30]
        buttons.append([{"text": "Как подключить UIII", "callback_data": "xp:help"}])
        rows = [
            f"• {c.connector_id} · {c.product_key} · {c.status} · {c.display_name} · scope={c.business_id or 'legacy'}"
            for c in st.connectors.values()
        ]
        return done(
            "🔌 Внешние продукты\n\n" + ("\n".join(rows) or "Коннекторов нет. /xp_add key env:SECRET_NAME Название")
            + "\n\nUIII: /xp_uiii_status ID\n/xp_uiii_config ID issuer audience controller purpose\n/xp_uiii_key_add ID kid public_key_base64\n/xp_uiii_key_revoke ID kid\n/xp_uiii_allow ID customer_ref kinds...\n/xp_uiii_deny ID customer_ref",
            markup={"inline_keyboard": buttons},
        )
    if op == "xp_add":
        p = need(2, "/xp_add key env:NAME|vault:NAME [название]")
        ch = xp.provision(
            st, product_key=p[0], display_name=" ".join(p[2:]) or p[0], secret_ref=p[1], business_id=business_id
        )
        return done(
            f"🔌 Коннектор {ch['connector_id']} создан (ожидает активации: /xp_activate {ch['connector_id']})", ch
        )
    if op == "xp_activate":
        cid = need(1, "/xp_activate ID")[0]
        return done("✅ Коннектор активирован", xp.activate(st, cid, secret=secret(cid)))
    if op == "xp_bind":
        p = need(3, "/xp_bind ID customer_ref customer_id")
        return done("🔗 Привязано", xp.bind(st, p[0], customer_ref=p[1], customer_id=p[2]))
    if op == "xp_attendance":  # verified UCR presence of a bound customer -> external evidence, nothing else changes
        from application.business_flows.ucr_attendance_pilot import attendance_evidence
        from runtime.handler_impl.domains.public_event_ops import read_ucr_attendance

        cid, ref, conference = need(3, "/xp_attendance ID customer_ref conference_id")[:3]
        customer = (st.connectors[cid].bindings.get(ref) if cid in st.connectors else None) or ""
        if not customer:
            raise ValueError("клиент не привязан: /xp_bind")
        read = read_ucr_attendance(effects, body, env, conference=conference, participant=ref)
        if not read.get("ok"):
            return done("🔒 Сервер конференций выключен или не настроен: посещаемость не проверена.")
        got = attendance_evidence(st, connector_id=cid, customer_id=customer, customer_ref=ref, canonical_request=read["request"],
                                  observation_key=f"ucr:{conference}", result=read["result"], received=datetime.fromtimestamp(now_ms / 1000, UTC))
        minutes = got["attendance"].total_connected_seconds // 60
        return done(f"🎥 Присутствие подтверждено: {minutes} мин." if got["fact"] else "🎥 Новых подтверждённых данных о присутствии нет.", got["fact"])
    if op == "xp_disable":
        return done("⛔ Коннектор отключён", xp.disable(st, need(1, "/xp_disable ID")[0]))
    if op == "xp_feedback":
        p = need(2, "/xp_feedback RECEIPT useful|incorrect|wrong_customer|revoked")
        if p[1] == "revoked" and not business_id:
            raise ValueError("Для отзыва выберите бизнес")
        change = xp.record_feedback(st, p[0], p[1])
        if p[1] == "revoked":
            row = st.receipts[p[0]]
            if xp.observation_scope(row) in st.revoked_observations:
                return done("Сигнал уже отозван")
            return done("⛔ Отзыв сигнала: " + p[0], change)
        return done("📝 Оценка записана", change)
    if op == "xp_value":
        cid = parts[0] if parts else None
        snap = xp.value_snapshot(st, cid)
        rows = xp.latest_observations(st, connector_id=cid)
        lines = []
        for row in rows[-15:]:
            obs = row["observation"]
            status = "отозван" if xp.observation_scope(row) in st.revoked_observations or obs["state"] == "retracted" else obs["state"]
            lines.append(f"{row['receipt_id']} · r{obs['revision']} · {status}")
        return done(
            "📈 Ценность сигналов\n" + "\n".join(f"{k}: {v}" for k, v in snap.items())
            + "\n\nПоследние сигналы:\n" + ("\n".join(lines) or "Нет сигналов")
            + "\n\nОтозвать: /xp_feedback RECEIPT revoked"
        )
    raw = str(body.get("raw_body") or "").encode("utf-8")
    h = {str(k).lower(): str(v) for k, v in dict(body.get("headers") or {}).items()}
    cid = str(body.get("connector_id") or "")
    try:
        fact, rid = xp.ingest_webhook(
            st,
            cid,
            secret=secret(cid),
            timestamp_header=h.get("x-businesaios-timestamp", ""),
            signature_header=h.get("x-businesaios-signature", ""),
            body=raw,
            now=datetime.fromtimestamp(now_ms / 1000, UTC),
        )
    except xp.SignatureError as exc:
        return done(f"rejected:{exc}")
    return done(f"accepted:{rid}" if fact else f"duplicate:{rid}", fact)

def customer_program_reply(body, op, arg, env, *, event_store, idempotency_path, send):
    """Apply the existing business scope gate before customer program access."""
    import time

    from application.business_flows import catalog, projection
    from application.business_flows.cockpit import markup
    from application.organization.registry import active_businesses
    from config.env_flags import env_bool
    from runtime.execution.context import current_execution_business_id
    from runtime.handler_impl.domains.business_catalog_ops import _program_completion_registry

    scope = str(body.get("business_id") or "")
    tenant_id = str(body["tenant_id"])
    if (not projection.bookings_business_scope_required() or not scope
            or scope not in dict(active_businesses(event_store, tenant_id=tenant_id))
            or current_execution_business_id() not in ("", None, scope)):
        return send(text="Откройте программы в боте нужного бизнеса.", ok=False, reason="business_scope_required")
    if not idempotency_path:
        return send(text="Программы пока недоступны. Попробуйте позже.",
                    reply_markup=markup([[("📚 Мои программы", "bk:programs:0"), ("🏠 Кабинет", "bk:home")]]))
    programs = _program_completion_registry(event_store=event_store, idempotency_path=idempotency_path)
    channel = str(body.get("channel") or "telegram")
    from application.business_autonomy.provider_messaging_binding import PRIVATE_CUSTOMER_REPLY_RECIPIENTS
    plain = channel in PRIVATE_CUSTOMER_REPLY_RECIPIENTS
    if plain or op == "orders_list":
        from crm.customer_registry import CustomerRegistry
        account = body.get("provider_account_id") if channel != "telegram" else None
        customer_id = CustomerRegistry.active_identity_owner(event_store, tenant_id=tenant_id, business_id=scope,
                                                              channel=channel, external_subject=str(body["user_id"]),
                                                              provider_account_id=account)
        if not customer_id:
            return send(text="Не удалось подтвердить Ваш аккаунт в этом бизнесе. Обратитесь к владельцу.")
        if account:
            body["_program_customer_reply"] = {"customer_id": customer_id, "account": account}
    if op == "orders_list":
        from pathlib import Path

        from reliability.idempotency_store import JsonlIdempotencyStore
        from runtime.executor_api_support import build_canonical_program_commerce
        from security.secret_vault import build_default_secret_vault

        def commerce():
            claims = JsonlIdempotencyStore(Path(idempotency_path).with_name("program-completion-idempotency.jsonl"))
            customers = CustomerRegistry(event_store=event_store, idempotency_store=claims, pii_vault=build_default_secret_vault())
            _, purchases, checkout, _, access = build_canonical_program_commerce(
                event_store=event_store, idempotency_store=claims, canonical_customers=customers)
            return purchases, checkout, access
        text, rows = catalog.customer_order_view(commerce, arg, tenant_id=tenant_id, business_id=scope,
            customer_id=customer_id, size=2 if plain else 4)
    else:
        text, rows = catalog.customer_program_view(programs, op, arg, tenant_id=tenant_id, business_id=scope,
        channel=channel, external_subject=str(body["user_id"]),
        completion_enabled=env_bool("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False),
        decision_id=str(env.decision.decision_id), recorded_at_ms=int(time.time()*1000),
        **({"page_size": 2, "title_limit": 45, "provider_account_id": body["provider_account_id"]} if plain else {}))
    if plain:
        commands = [f"{label[:30]}:\n{command}" for row in rows for label, command in row if command.startswith(("bk:program", "bk:done:", "bk:orders:"))]
        return send(text=text + "\n\nОтправьте код нужного действия отдельным сообщением:\n" + "\n".join(commands))
    return send(text=text, reply_markup=markup(rows))


def native_account_review(event_store, *, tenant_id: str, actor_id: str, arg: str, bound_business_id: str) -> tuple[str, bool]:
    from application.organization.account_review import review_account_consolidation
    from config.env_flags import env_bool
    from core.admin.roles_read_model import account_review_business
    from runtime.safety import verified_primary_telegram_actor

    unavailable = "Проверка недоступна для этого аккаунта или устарела."
    if not env_bool("BAI_WEB_TEAM_ROLES_ENABLED", False) or not verified_primary_telegram_actor(tenant_id, actor_id):
        return unavailable, False
    parts = arg.split()
    if not parts or (len(parts) != 1 and (len(parts) != 3 or parts[1] not in ("confirm", "withdraw"))):
        return "Введите /accountreview КОД из кабинета владельца.", False
    try:
        business_id = account_review_business(event_store, tenant_id=tenant_id, review_id=parts[0])
        if bound_business_id and bound_business_id != business_id:
            return unavailable, False
        action = parts[1] if len(parts) == 3 else "participant_status"
        plan = review_account_consolidation(event_store, tenant_id=tenant_id, business_id=business_id, actor_id=actor_id,
            action=action, body={"review_id": parts[0], "preview_fingerprint": parts[2] if len(parts) == 3 else ""})
    except (KeyError, ValueError):
        return unavailable, False
    if not plan["review_valid"]:
        return ("Подтверждение отозвано.", True) if actor_id in plan["withdrawn_account_ids"] else (unavailable, False)
    prefix = f"/accountreview {parts[0]}"
    fingerprint = plan["preview_fingerprint"]
    status = "Ваш доступ подтверждён." if actor_id in plan["confirmed_account_ids"] else f"Подтвердить только свой доступ:\n{prefix} confirm {fingerprint}"
    return (f"Проверка доступа: {plan['source_user_id']} → {plan['target_user_id']}\n{status}"
            f"\nОтказаться или отозвать подтверждение:\n{prefix} withdraw {fingerprint}\nОбъединение и изменение прав не выполняются."), True
