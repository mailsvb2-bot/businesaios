"""One executor-side sales draft, using existing provider effect and idempotency owner."""

from pathlib import Path
from uuid import uuid4

from application.business_flows import projection
from application.business_flows import sales as sl
from application.business_flows import sales_ai as sa
from reliability.idempotency_contract import IdempotencyResolution
from reliability.idempotency_scope import build_idempotency_key
from reliability.idempotency_store import JsonlIdempotencyStore


def record_consent_setting(done, change, *, event_store, tenant_id, scope, decision_id, authorized, record):
    """Serialize and verify the consent mutation before acknowledging the owner."""
    change["value"] = sa.normalize_setting(change["key"], change["value"])
    with sa.consent_serialization(event_store, tenant_id, scope):
        if not authorized():
            return {"ok": False, "reason": "sales_ai_access_revoked"}
        change["ai_consent_epoch"] = str(decision_id)
        if change["key"] == "sales_ai" and change["value"] == "on":
            change["ai_consent_target"] = sa.provider_target(sa.provider_key())
        if not record(change, lambda: [sa.latest_consent_setting(sa.read_snapshot(event_store, tenant_id, scope)[1], scope, change["key"])]):
            return {"ok": False, "reason": "sales_ai_consent_not_recorded"}
    suffix = " — провайдер недоступен; разрешение не подтверждено" if change.get("ai_consent_target") == "" else ""
    return done(f"⚙️ {change['key']} = {change['value']}{suffix}")


def reserve_source_draft(path, tenant_id, business_id, lead_id, receipt):
    """Mark a request reserved before egress; never retry an uncertain call."""
    if not path or not receipt:
        return False
    scope = business_id or ""
    key = build_idempotency_key(tenant_id=tenant_id, namespace="sales_ai_draft", operation="prepare",
        key=f"{scope}:{lead_id}:{receipt}", semantic_scope={"business_id":scope,"lead_id":lead_id,"source_digest":receipt})
    try:
        store = JsonlIdempotencyStore(Path(path))
        owner = uuid4().hex
        claim = store.reserve(key=key, owner_id=owner, lease_ttl_seconds=300)
        if claim.resolution is not IdempotencyResolution.ACCEPTED:
            return False
        store.mark_completed(key=key, owner_id=owner, result_ref=receipt)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def draft_reply(send, body, effects, st, arg, *, decision, tenant_id, event_store, idempotency_path=None, authorized, expected=None):
    """/lead_ai N | текст клиента -> draft reply note + optional stage button (never sent to the customer)."""
    from application.business_flows import cockpit as cp
    from application.business_flows import cockpit_sales as cs

    def review_markup(event, token):
        rows = [[(cs.EVENT_LABELS[event], f"cpm:sales-ev:{token}:{event}")]] if event else []
        return cp.markup([*rows, [("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")]])

    ref, sep, text = (x.strip() for x in arg.partition("|"))
    lead = sl.pick(st, ref)
    scope = str(body.get("business_id") or "") or None
    def read_context():
        facts, consent = sa.read_snapshot(event_store, tenant_id, scope)
        current, provider = sl.replay(facts).leads.get(lead.lead_id), sa.provider_key()
        target = sa.provider_target(provider)
        stamp = sa.review_context(current, facts, consent, scope, provider, target=target) if current else ""
        return consent, facts, provider, stamp, current, target

    def persist(fact):
        fact.update(tenant_id=tenant_id, business_id=scope or "", user_id=str(body["user_id"]))
        recorded = effects.track_event(decision_id=decision.decision_id, correlation_id=decision.correlation_id,
            user_id=fact["user_id"], event_type="sales_pipeline@v1", payload=fact)
        return isinstance(recorded, dict) and recorded.get("ok") is True and fact in read_context()[1]

    consent, facts, provider, context, current, target = read_context()
    def is_current():
        return bool(context and authorized() and read_context()[3] == context)

    def stale():
        return send("Черновик ИИ устарел. Откройте актуальную карточку лида.") if authorized() else {"ok": False, "reason": "sales_ai_access_revoked"}

    if current is None or not authorized() or expected and (sep or context != expected["review_context"]):
        return stale()
    lead = current
    settings = sa.scoped_settings(consent, scope)
    try:
        mode = sa.egress_permit(settings, provider)
    except PermissionError as exc:
        return send(f"🔒 {exc}")
    if not target or target != sa.consent_target(consent, scope):
        return send("Нет сообщения с актуальным разрешением ИИ для этого провайдера. Повторно включите /setting sales_ai = on.")
    if not sa.eligible(lead):
        return send("ИИ-черновик недоступен: лид закрыт или клиент отказался от контакта.")
    if not is_current():
        return stale()
    receipt = ""
    if not sep:
        text, receipt = sa.latest_customer_evidence(facts, lead.lead_id, capture=sa.capture_context(consent, scope, provider, target=target))
        if not text or not receipt or expected and receipt != expected["source_digest"]:
            return send("Последнего сообщения с текущим разрешением ИИ нет. Повтор автоматически не отправляется. Введите текст: /lead_ai ID | сообщение.")
        cached = sa.prior_source_draft(facts, lead.lead_id, receipt, context)
        if cached.get("ai_draft_reply") and is_current():
            return send(f"🤖 {lead.name}: уже сохранённый черновик (не отправлен клиенту)\n\n{cached['ai_draft_reply']}",
                        None, review_markup(cached.get("ai_review_event"), cached["ai_review_token"]))
    clean, redacted = sa.prepare_text(text, mode=mode)
    system, user = sa.prompt(lead, clean)
    def attempted(fact):
        return fact.get("lead_id") == lead.lead_id and fact.get("ai_source_digest") == receipt

    if receipt:
        if any(map(attempted, facts)) or not reserve_source_draft(idempotency_path, tenant_id, scope, lead.lead_id, receipt):
            return send("Запрос черновика уже зарезервирован либо журнал недоступен. Повтор автоматически не отправляется. Проверьте карточку лида.")
        attempt = {"step":"ai_triage_attempt", "lead_id":lead.lead_id, "ai_source_digest":receipt, "ai_attempt_id":uuid4().hex}
        if not is_current() or not persist(attempt) or sum(map(attempted, read_context()[1])) != 1:
            return send("Запрос ИИ не запущен: журнал или разрешение изменились. Повтор автоматически не отправляется.")
    # Revalidate after the durable attempt, immediately before provider egress.
    with sa.consent_serialization(event_store, tenant_id, scope), sa.authorization_serialization(event_store, tenant_id, shared=True):
        allowed_now = is_current()
        if allowed_now:
            out = effects.marketing_llm_complete(
                decision_id=str(decision.decision_id), correlation_id=str(decision.correlation_id),
                admin_id=str(body.get("user_id") or "owner"), system=system, user=user, expected_target=target,
            )
    if not allowed_now:
        return send("Запрос ИИ устарел. Запрос не отправлен.")
    # Provider return is not permission to attach an old answer to a newly
    # changed conversation or an owner whose role/consent has been revoked.
    if not is_current():
        return stale()
    if not (isinstance(out, dict) and out.get("ok")):
        return send("⚠️ ИИ сейчас недоступен. Результат запроса не подтверждён; автоматического повтора не будет." if receipt else "⚠️ ИИ сейчас недоступен.")
    analysis = sa.parse_analysis(str(out.get("text") or ""))
    note, event = sa.suggestion(lead, analysis)
    token = "ai_" + uuid4().hex[:24]
    note.update(ai_review_context=context, ai_review_token=token, ai_review_event=event)
    if receipt:
        note.update(ai_source_digest=receipt, ai_draft_reply=analysis["reply"])
    from application.business_flows import ladder as ld

    facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1", business_id=scope)
    steps, _ = ld.replay(facts if scope else [p for p in facts if not p.get("business_id")])
    offer = sa.verified_offer(steps, analysis)
    flag = (f"\n\n🪜 Подходящий шаг лестницы: {offer['title']}" if offer else "") + (
        "\n(контакты скрыты перед отправкой в ИИ)" if redacted else ""
    )
    text = f"🤖 {lead.name}: черновик ответа (не отправлен клиенту)\n\n{analysis['reply']}{flag}"
    if not is_current():
        return stale()
    if receipt and not persist(note):
        return send("Черновик ИИ не подтверждён в журнале. Повтор автоматически не отправляется.")
    return send(text, None if receipt else note, review_markup(event, token)) if is_current() else stale()


def draft_source_web(body, effects, decision, *, event_store, idempotency_path):
    from application.decisioning.authenticated_command import durable_experiment_owner
    from config.env_flags import env_bool
    from contracts.action_budget import sales_ai_source_coordinates

    tenant, scope, actor = (body.get(k) for k in ("tenant_id","business_id","actor_id"))
    coordinates = sales_ai_source_coordinates("sales_pipeline@v1", body)
    def authorized():
        return bool(coordinates and env_bool("BAI_CUSTOMER_CARD_SALES_ENABLED", False) and durable_experiment_owner(event_store, tenant, scope, actor) and sa.current_source_draft(event_store, tenant, scope, coordinates) is not None)
    if not authorized():
        return {"ok":False,"reason":"sales_ai_source_unavailable"}
    def result(_text, _change=None, _markup=None):
        current = sa.current_source_draft(event_store, tenant, scope, coordinates) if authorized() else None
        return {"ok":True,"status":"verified","sales_ai_receipt":current["ai_review_token"],"customer_message_sent":False} if current and current.get("ai_draft_reply") else {"ok":False,"reason":"sales_ai_source_unverified"}
    facts, _ = sa.read_snapshot(event_store, tenant, scope)
    try:
        return draft_reply(result, body, effects, sl.replay(facts), coordinates["lead_id"], decision=decision, tenant_id=tenant,
            event_store=event_store,idempotency_path=idempotency_path,authorized=authorized,expected=coordinates)
    except (ValueError, LookupError, RuntimeError):
        return {"ok":False,"reason":"sales_ai_source_unverified"}
