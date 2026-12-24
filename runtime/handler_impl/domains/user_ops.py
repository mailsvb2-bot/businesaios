from __future__ import annotations

from runtime.handler_impl.core.payloads import (
    clamp_int,
    optional_dict,
    optional_str,
    require_mapping,
    required_str,
)
from runtime.handlers.delivery_contract import delivery_kwargs


def handle_answer_callback(payload, effects, env):
    payload = require_mapping(payload or {})
    user_id = required_str(
        {"user_id": payload.get("user_id") or (env.decision.payload or {}).get("user_id") or "unknown"},
        "user_id",
    )
    callback_query_id = required_str(payload, "callback_query_id")
    return effects.answer_callback_query(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        user_id=user_id,
        callback_query_id=callback_query_id,
        text=optional_str(payload, "text"),
        show_alert=bool(payload.get("show_alert", False)),
    )


def handle_send_audio(payload, effects, env):
    payload = require_mapping(payload)
    return effects.send_audio(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        business_id=optional_str(payload, "business_id") or "",
        user_id=required_str(payload, "user_id"),
        path=required_str(payload, "path"),
        kind=str(payload.get("kind") or "voice"),
        caption=optional_str(payload, "caption"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        channel=str(payload.get("channel") or "telegram"),
    )


def handle_send_weather(payload, effects, env):
    payload = require_mapping(payload)
    return effects.send_weather(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        user_id=required_str(payload, "user_id"),
        city=required_str(payload, "city"),
        **delivery_kwargs(payload),
    )


def handle_set_user_setting(payload, effects, env):
    payload = require_mapping(payload)
    return effects.set_user_setting(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        user_id=required_str(payload, "user_id"),
        key=required_str(payload, "key"),
        value=payload.get("value"),
        notify_text=optional_str(payload, "notify_text"),
        notify_reply_markup=optional_dict(payload, "notify_reply_markup"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        **delivery_kwargs(payload),
    )


def handle_log_mood(payload, effects, env):
    payload = require_mapping(payload)
    score = clamp_int(int(payload.get("score", 0)), min_value=0, max_value=10)
    return effects.log_mood(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=required_str(payload, "tenant_id"),
        user_id=required_str(payload, "user_id"),
        score=score,
        note=optional_str(payload, "note"),
        notify_text=optional_str(payload, "notify_text"),
        notify_reply_markup=optional_dict(payload, "notify_reply_markup"),
        callback_query_id=optional_str(payload, "callback_query_id"),
        channel=str(payload.get("channel") or "telegram"),
        channel_policy=optional_dict(payload, "channel_policy"),
    )


PRIVACY_EXPORT_LINK_TTL_MS = 15 * 60_000


def privacy_export_link(facts, key: str, *, now_ms: int) -> str:
    """Person the still valid, unused link was issued to, or ""."""
    issued = next((p for p in facts if p.get("export_key") == key and p.get("step") == "link_issued"), None)
    used = any(p.get("export_key") == key and p.get("step") == "downloaded" for p in facts)
    return str(issued["user_id"]) if issued and not used and now_ms < int(issued["expires_ms"]) else ""


def _privacy_export_download(body, effects, env, *, event_store, now_ms):
    """Burns the one-time link; the archive itself is built by the page and is never stored."""
    from application.business_flows.projection import flow_payloads
    from contracts.action_budget import SCHEDULED_INTERNAL_ONLY

    tenant_id, user_id, key = required_str(body, "tenant_id"), required_str(body, "user_id"), required_str(body, "arg")
    if privacy_export_link(flow_payloads(event_store, tenant_id=tenant_id, event_type="privacy_export@v1"), key, now_ms=now_ms) != user_id:
        return {"ok": False, "status": "rejected", "reason": "privacy_export_link_invalid"}
    saved = effects.track_event(decision_id=env.decision.decision_id, correlation_id=env.decision.correlation_id, user_id=user_id,
                                event_type="privacy_export@v1", payload={"tenant_id": tenant_id, "user_id": user_id, "step": "downloaded", "export_key": key})
    return {"ok": bool((saved or {}).get("ok")), "status": SCHEDULED_INTERNAL_ONLY}


def handle_privacy_export(payload, effects, env, *, event_store):
    """Self-service personal-data export: the requester sees only their own data; the archive opens by a one-time link."""
    import secrets
    import time
    from collections import Counter

    from core.privacy.data_rights import DataExportRequest, DataRightsService
    from runtime.platform.config.env_flags import env_str
    from runtime.platform.privacy.event_store_data_source import (
        ClientFactsDataSource,
        EventStoreUserDataSource,
        sha256_hex,
    )

    body, now_ms = require_mapping(payload or {}), int(time.time() * 1000)
    if body.get("op") == "download":
        return _privacy_export_download(body, effects, env, event_store=event_store, now_ms=now_ms)
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    markup, link = None, {}
    try:
        service = DataRightsService(sources={"events": EventStoreUserDataSource(event_store), "business_records": ClientFactsDataSource(event_store)})
        sources = service.export_user(DataExportRequest(tenant_id=tenant_id, user_id=user_id))["sources"]
        items = [*sources["events"]["items"], *sources["business_records"]["items"]]
        types = Counter(str((i if isinstance(i, dict) else vars(i)).get("event_type") or "?") for i in items)
        lines = [f"• {name}: {count}" for name, count in types.most_common(15)]
        text = "🔐 Ваши данные\n\n" + f"Записей: {len(items)}\n" + ("\n".join(lines) or "Записей нет.")
        track, ok = "privacy_export@v1", True
        base = env_str("PUBLIC_BASE_URL", "").strip().rstrip("/")
        if items and base.startswith("https://"):
            token = secrets.token_urlsafe(32)
            link = {"step": "link_issued", "export_key": sha256_hex(token), "expires_ms": now_ms + PRIVACY_EXPORT_LINK_TTL_MS}
            markup = {"inline_keyboard": [[{"text": "📦 Скачать архив", "url": f"{base}/clientplatform/my-data/{token}"}]]}
            text += "\n\nПолный архив — по кнопке. Ссылка одноразовая и действует 15 минут, не пересылайте её."
    except Exception as exc:
        text, track, ok = "🔐 Не удалось собрать выгрузку данных. Попробуйте позже.", "privacy_export_failed@v1", False
        types, items = {"error": exc.__class__.__name__}, []
    delivery = effects.send_message(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=tenant_id,
        user_id=user_id,
        text=text,
        reply_markup=markup,
        track_event_type=track,
        track_payload={"tenant_id": tenant_id, "user_id": user_id, "records": len(items), "types": dict(types), **link},
        **delivery_kwargs(body),
    )
    from runtime.handler_impl.domains.admin_ops import _card_outcome

    # Same evidence contract as admin_user_card: the verifier needs the delivery
    # receipt as router_evidence, otherwise the update is retried and re-sent.
    return _card_outcome(delivery=delivery, ok=ok, reason="" if ok else "export_failed")


PRIVACY_DELETE_CONFIRMATION = "ПОДТВЕРЖДАЮ"


def handle_privacy_delete(payload, effects, env, *, event_store, decision_copies=None):
    """Self-service PD deletion (two-step): the requester's events and every archived copy of them.

    The receipt carries only a pseudonymous subject hash and counts, never the
    deleted content; bookings made by the user disappear with their events.
    What the business recorded itself (payments, its own notes) stays as its accounts,
    and a refusal of messages stays so that nobody writes to the person again.
    """
    from application.business_flows.projection import stable_id
    from core.admin.roles_read_model import platform_admin, role_bindings
    from core.privacy.data_rights import DataDeleteRequest, DataRightsService
    from runtime.handler_impl.domains.admin_ops import _card_outcome
    from runtime.platform.privacy.event_store_data_source import DecisionCopiesDataSource, EventStoreUserDataSource

    body = require_mapping(payload or {})
    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    confirmed = str(body.get("arg") or "").strip().upper() == PRIVACY_DELETE_CONFIRMATION
    track, ok, receipt = None, True, {"tenant_id": tenant_id, "subject": stable_id("subject", tenant_id, user_id)}
    if platform_admin(user_id) or any(role_bindings(event_store, tenant_id=tenant_id, user_id=user_id).values()):
        text = ("🗑 Вы работаете в команде бизнеса, и под вашим именем записаны его клиенты, платежи и настройки. "
                "Сначала снимите с себя роль в команде: /team, затем повторите удаление.")
    elif not confirmed:
        text = (
            "🗑 Удаление персональных данных\n\nБудут удалены все ваши записи: сообщения, настроения, записи на слоты, "
            "и их копии в архивах.\nОстанутся: учёт самого бизнеса (например, принятые платежи) и ваши отказы от рассылок.\n"
            f"Действие необратимо. Для подтверждения отправьте:\n/delete_my_data {PRIVACY_DELETE_CONFIRMATION}"
        )
    else:
        try:
            service = DataRightsService(sources={  # copies first: they are found through the events
                **({"copies": DecisionCopiesDataSource(event_store, **decision_copies, current_decision_id=str(env.decision.decision_id))} if decision_copies else {}),
                "events": EventStoreUserDataSource(event_store)})
            result = service.delete_user(DataDeleteRequest(tenant_id=tenant_id, user_id=user_id))
            deleted = int(result["deleted"]["events"])
            text, track = f"🗑 Готово: удалено записей — {deleted}. Данные удалены безвозвратно.", "privacy_deleted@v1"
            receipt["deleted"] = deleted
        except Exception as exc:
            text, track, ok = "🗑 Не удалось удалить данные. Попробуйте позже.", "privacy_delete_failed@v1", False
            receipt["error"] = exc.__class__.__name__
    delivery = effects.send_message(
        decision_id=env.decision.decision_id,
        correlation_id=env.decision.correlation_id,
        tenant_id=tenant_id,
        user_id=user_id,
        text=text,
        reply_markup=None,
        track_event_type=track,
        track_payload=receipt if track else None,
        **delivery_kwargs(body),
    )
    return _card_outcome(delivery=delivery, ok=ok, reason="" if ok else "delete_failed")
