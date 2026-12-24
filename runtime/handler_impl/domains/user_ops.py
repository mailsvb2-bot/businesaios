from __future__ import annotations

from runtime.handler_impl.core.payloads import (
    clamp_int,
    optional_dict,
    optional_str,
    require_mapping,
    required_str,
)
from runtime.handlers.delivery_contract import delivery_kwargs


class _OwnerChat:
    """Text model of the executor for owner drafts. Its answer is only a draft: the owner reads and confirms it."""

    def __init__(self, body, effects, env):
        self._body, self._effects, self._env = body, effects, env

    def chat(self, messages, *, temperature: float = 0.0, max_tokens: int = 0) -> str | None:
        by_role = {m["role"]: m["content"] for m in messages}
        out = self._effects.marketing_llm_complete(
            decision_id=str(self._env.decision.decision_id), correlation_id=str(self._env.decision.correlation_id),
            admin_id=str(self._body.get("user_id") or "owner"), system=by_role["system"], user=by_role["user"])
        return str(out.get("text") or "") if isinstance(out, dict) and out.get("ok") else None


def owner_chat(body, effects, env) -> _OwnerChat | None:
    """Only the Russian providers receive owner texts; without one the deterministic draft is used."""
    from application.business_flows.sales_ai import RUSSIAN_PROVIDERS
    from config.env_flags import env_str

    provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
    return _OwnerChat(body, effects, env) if provider in RUSSIAN_PROVIDERS and hasattr(effects, "marketing_llm_complete") else None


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

    from application.business_flows.public_business_entry import public_web_base
    from core.privacy.data_rights import DataExportRequest, DataRightsService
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
        base = public_web_base()
        if items and base:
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


def native_account_review(event_store, *, tenant_id: str, actor_id: str, arg: str, bound_business_id: str, merge=None) -> tuple[str, bool]:
    from application.organization.account_review import review_account_consolidation
    from config.env_flags import env_bool
    from core.admin.roles_read_model import account_review_business, platform_admin
    from runtime.safety import verified_primary_telegram_actor

    unavailable = "Проверка недоступна для этого аккаунта или устарела."
    if not env_bool("BAI_WEB_TEAM_ROLES_ENABLED", False) or not verified_primary_telegram_actor(tenant_id, actor_id):
        return unavailable, False
    parts = arg.split()
    if merge is not None and platform_admin(actor_id):
        return _operator_account_merge(event_store, tenant_id=tenant_id, operator_id=actor_id, arg=arg, merge=merge)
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
            f"\nОтказаться или отозвать подтверждение:\n{prefix} withdraw {fingerprint}\nОбъединяет аккаунты только администратор платформы после двух подтверждений."), True


MERGE_REFUSALS = {
    "account_review_stale": "Состояние изменилось или срок проверки истёк. Начните новую проверку в кабинете.",
    "account_merge_needs_both_confirmations": "Нужны подтверждения обоих аккаунтов.",
    "account_merge_nonlocal_access": "У одного из аккаунтов есть права вне этого бизнеса. Сначала снимите их: /team.",
    "account_merge_reason_required": "Укажите причину (от 3 символов).",
}


def _operator_account_merge(event_store, *, tenant_id: str, operator_id: str, arg: str, merge) -> tuple[str, bool]:
    """Platform administrator: review the plan, then approve exactly that plan with its code and a reason.
    An explained refusal is a delivered answer (True), not a failed effect."""
    import time

    from application.organization.account_review import begin_account_merge
    from core.admin.roles_read_model import account_merge_record, account_review_business, account_review_records

    review_id, _, rest = arg.strip().partition(" ")
    verb, _, tail = rest.strip().partition(" ")
    fingerprint, _, reason = tail.strip().partition(" ")
    try:
        business_id = account_review_business(event_store, tenant_id=tenant_id, review_id=review_id)
        if verb == "merge":
            plan = begin_account_merge(event_store, tenant_id=tenant_id, business_id=business_id, operator_id=operator_id,
                                       review_id=review_id, fingerprint=fingerprint, reason=" ".join(reason.split()))
            if not plan["merged"] and not merge(plan):
                return "⚠️ Объединение начато, но не закончено. Повторите ту же команду.", True
            return f"✅ Аккаунты объединены: {plan['source_user_id']} → {plan['target_user_id']}. Права и открытые заявки переданы, история сохранена.", True
        if verb:
            return "Формат: /accountreview КОД merge ОТПЕЧАТОК причина", True
        if done := account_merge_record(event_store, tenant_id=tenant_id, review_id=review_id):
            return (f"Объединение {done['source_user_id']} → {done['target_user_id']}: "
                    + ("выполнено." if done["merged"] else "начато, но не закончено. Повторите команду merge.")), True
        plan = account_review_records(event_store, tenant_id=tenant_id, business_id=business_id, review_id=review_id, now_ms=int(time.time() * 1000))
    except KeyError:
        return "Проверка не найдена.", True
    except ValueError as exc:
        return MERGE_REFUSALS.get(str(exc), "Объединение недоступно."), True
    state = f"Подтвердили: {len(plan['confirmed_account_ids'])} из 2" if plan["review_valid"] else MERGE_REFUSALS["account_review_stale"]
    return (f"Объединение аккаунтов {plan['source_user_id']} → {plan['target_user_id']}\nБизнес: {business_id}\n{state}\n"
            f"Права источника: {', '.join(plan['source_roles'])}\nНовые права получателя: {', '.join(plan['proposed_role_expansion']) or 'нет'}\n"
            + ("⛔ " + MERGE_REFUSALS["account_merge_nonlocal_access"] + "\n" if "nonlocal_access_requires_platform_review" in plan["blockers"] else "")
            + f"\nОбъединить:\n/accountreview {review_id} merge {plan['preview_fingerprint']} причина"), True


def merge_accounts(plan, effects, env, *, event_store, tenant_id: str, operator_id: str) -> bool:
    """Executor side of an approved plan: rights and open leads move, history stays. Every step may be repeated safely."""
    from application.business_flows import sales as sl
    from application.business_flows.projection import flow_payloads
    from core.admin.roles_read_model import role_bindings

    source, target, business_id = plan["source_user_id"], plan["target_user_id"], plan["business_id"]
    trace = {"decision_id": env.decision.decision_id, "correlation_id": env.decision.correlation_id}
    for user, enabled in ((target, True), (source, False)):  # nobody loses access before the other has it
        for role in plan["source_roles"]:
            effects.admin_set_role(**trace, tenant_id=tenant_id, admin_id=operator_id, target_user_id=user, role=role, enabled=enabled, business_id=business_id)
    leads = sl.replay(flow_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1", business_id=business_id)).leads.values()
    facts = [("sales_pipeline@v1", {"step": "lead_assigned", "lead_id": lead.lead_id, "assignee": target, "business_id": business_id})
             for lead in leads if lead.assignee == source and lead.stage not in (sl.Stage.WON, sl.Stage.LOST)]
    held = role_bindings(event_store, tenant_id=tenant_id, user_id=target).get(business_id, set())
    if not set(plan["source_roles"]) <= held or role_bindings(event_store, tenant_id=tenant_id, user_id=source).get(business_id):
        return False
    facts.append(("account_consolidation_review@v1", {"step": "merged", **{key: plan[key] for key in ("business_id", "review_id", "preview_fingerprint")}}))
    return all((effects.track_event(**trace, user_id=operator_id, event_type=event_type, payload={"tenant_id": tenant_id, "user_id": operator_id, **payload})
                or {}).get("ok") for event_type, payload in facts)  # stops at the first unsaved fact, "merged" is the last one


def platform_resources(body, effects, env, *, event_store, done):
    """Operator only. A typed command shows the status; the schedule warns the operator chats when something changes."""
    from application.business_flows import platform_resources as pr
    from config.env_flags import env_csv, env_str
    from core.admin.roles_read_model import platform_admin

    tenant_id, user_id = required_str(body, "tenant_id"), required_str(body, "user_id")
    if not platform_admin(user_id):
        return done("Доступно только администратору платформы.")
    trace = {"decision_id": env.decision.decision_id, "correlation_id": env.decision.correlation_id, "tenant_id": tenant_id}
    snapshot = effects.read_platform_resources(**trace, user_id=user_id)
    if not snapshot["usage"].get("error"):
        try:
            pr.counters(snapshot["usage"])
        except ValueError as exc:
            snapshot["usage"] = {"error": str(exc)}
    chats = env_csv("BAI_RESOURCE_ALERT_CHAT_IDS")  # never the administrators' private chats by default
    if body["op"] != "platform_watch":
        return done(pr.status_text(snapshot) + ("" if chats else "\n\nАвтоматические предупреждения выключены: не заданы чаты BAI_RESOURCE_ALERT_CHAT_IDS."))
    from application.business_flows.projection import flow_payloads
    from runtime.handler_impl.domains.admin_ops import _card_outcome

    saved = pr.last_state(flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"))
    state, alerts = pr.evaluate(snapshot, saved.get("state"), balance_thresholds=env_str("BAI_BALANCE_ALERT_THRESHOLDS", pr.DEFAULT_BALANCE_THRESHOLDS))
    queue = [x for x in saved.get("pending") or [] if x["chat"] in chats]  # what an operator chat has not received yet
    if alerts:
        text = "🧠 Ресурсы платформы\n\n" + "\n\n".join(alerts)
        queue += [{"chat": chat, "text": text[:3900]} for chat in chats]
    left = []
    for item in queue:
        try:
            out = effects.send_message(**trace, user_id=item["chat"], text=item["text"], channel="telegram", channel_policy=None)
        except OSError:  # a repeated warning is better than a lost one
            out = {"ok": False}
        outcome = _card_outcome(delivery=out, ok=True)
        body.setdefault("_scheduled_deliveries", []).append(outcome)
        if not outcome["ok"]:
            left.append(item)
    fact = {"step": pr.STEP, "state": state, "pending": left[-20:]}
    changed = fact != {key: saved.get(key) for key in fact}
    return done("", fact if changed else None)


MEDIA_REFUSALS = {
    "media_too_large": "Файл больше 20 МБ: Telegram не отдаёт такие файлы ботам. Выложите его на Яндекс Диск и пришлите ссылку.",
    "media_type_unsupported": "Такой тип файла не принимается. Подойдут JPG, PNG, WEBP, GIF, MP4, MOV, WEBM, MP3, OGG, M4A, WAV, PDF, TXT, EPUB, Word, Excel и PowerPoint.",
    "telegram_file_unavailable": "Telegram не отдал файл. Пришлите его ещё раз.",
    "ad_cabinet_not_connected": "Рекламный кабинет не подключён: загружать некуда.",
    "creative_image_invalid": "Кабинет принимает картинки JPG, PNG, GIF и ролики MP4, MOV, WEBM.",
}


def store_owner_media(body, effects, env, *, business_id, **source):
    """The owner's file, or a finished render, fetched and kept by the executor. A refusal is a text for the person."""
    receive = getattr(effects, "receive_media", None)
    if not callable(receive):
        raise ValueError("Приём файлов в этом исполнителе недоступен.")
    try:
        return receive(tenant_id=required_str(body, "tenant_id"), business_id=business_id, user_id=required_str(body, "user_id"),
                       decision_id=str(env.decision.decision_id), correlation_id=str(env.decision.correlation_id), **source)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(MEDIA_REFUSALS.get(str(exc), "Файл не сохранён. Пришлите его ещё раз.")) from exc


def sweep_media(event_store, *, tenant_id, business_id):
    """Delete stored files that neither a lesson nor an event visual uses any more."""
    from application.business_flows import event_series as es
    from application.business_flows import media_library
    from application.business_flows.projection import flow_payloads
    from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry

    used = ProgramPublicationRegistry(event_store=event_store, idempotency_store=None).media_references(tenant_id=tenant_id, business_id=business_id)
    assets = es.replay(es.expand(flow_payloads(event_store, tenant_id=tenant_id, event_type="event_series@v1"))).assets
    used |= {a["media_reference"] for a in assets.values()}
    return media_library.prune(used, tenant_id=tenant_id, business_id=business_id)
