"""One executor-side sales draft, using existing provider effect and idempotency owner."""

from pathlib import Path
from uuid import uuid4

from application.business_flows import projection
from application.business_flows import sales as sl
from application.business_flows import sales_ai as sa
from reliability.idempotency_contract import IdempotencyResolution
from reliability.idempotency_scope import build_idempotency_key
from reliability.idempotency_store import JsonlIdempotencyStore
from shared.env_access import env_str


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


def draft_reply(send, body, effects, st, arg, *, decision, tenant_id, event_store, idempotency_path=None, authorized):
    """/lead_ai N | текст клиента -> draft reply note + optional stage button (never sent to the customer)."""
    from application.business_flows import cockpit as cp
    from application.business_flows import cockpit_sales as cs
    ref, sep, text = (x.strip() for x in arg.partition("|"))
    lead = sl.pick(st, ref)
    scope = str(body.get("business_id") or "") or None
    def read_context():
        consent = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1")
        facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1", business_id=scope)
        facts = facts if scope else [fact for fact in facts if not fact.get("business_id")]
        current = sl.replay(facts).leads.get(lead.lead_id)
        provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
        stamp = sa.review_context(current, facts, consent, scope, provider) if current else ""
        return consent, facts, provider, stamp, current

    consent, facts, provider, context, current = read_context()
    if current is None:
        return send("Черновик устарел. Откройте актуальную карточку лида.")
    lead = current
    settings = sa.scoped_settings(consent, scope)
    def is_current():
        return bool(context and authorized() and read_context()[3] == context)
    if not is_current():
        return send("Черновик устарел. Откройте актуальную карточку лида.")
    try:
        mode = sa.egress_permit(settings, provider)
    except PermissionError as exc:
        return send(f"🔒 {exc}")
    receipt = ""
    if not sep:
        text, receipt = sa.latest_customer_evidence(facts, lead.lead_id, capture=sa.capture_context(consent, scope, provider))
        if not text or not receipt:
            return send("Последнего сообщения с текущим разрешением ИИ нет. Повтор автоматически не отправляется. Введите текст: /lead_ai ID | сообщение.")
        cached = sa.prior_source_draft(facts, lead.lead_id, receipt, context)
        if cached.get("ai_draft_reply") and is_current():
            event = cached.get("ai_review_event")
            rows = [[(cs.EVENT_LABELS[event], f"cpm:sales-ev:{cached['ai_review_token']}:{event}")]] if event else []
            rows.append([("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")])
            return send(f"🤖 {lead.name}: уже сохранённый черновик (не отправлен клиенту)\n\n{cached['ai_draft_reply']}", None, cp.markup(rows))
    clean, redacted = sa.prepare_text(text, mode=mode)
    system, user = sa.prompt(lead, clean)
    if receipt and not reserve_source_draft(idempotency_path, tenant_id, scope, lead.lead_id, receipt):
        return send("Запрос черновика уже зарезервирован либо журнал недоступен. Повтор автоматически не отправляется. Проверьте карточку лида.")
    # Re-read the same business's current consent before the existing
    # provider effect. A change cannot authorize this previously planned call.
    if not is_current():
        return send("Запрос ИИ устарел. Запрос не отправлен.")
    dec = decision
    if receipt:
        attempt = {"step":"ai_triage_attempt", "lead_id":lead.lead_id, "ai_source_digest":receipt,
                   "tenant_id":tenant_id, "business_id":scope or "", "user_id":str(body["user_id"])}
        recorded = effects.track_event(decision_id=dec.decision_id, correlation_id=dec.correlation_id,
            user_id=attempt["user_id"], event_type="sales_pipeline@v1", payload=attempt)
        if not (isinstance(recorded, dict) and recorded.get("ok") is True and attempt in read_context()[1] and is_current()):
            return send("Запрос ИИ не запущен: журнал или разрешение изменились. Повтор автоматически не отправляется.")
    out = effects.marketing_llm_complete(
        decision_id=str(dec.decision_id),
        correlation_id=str(dec.correlation_id),
        admin_id=str(body.get("user_id") or "owner"),
        system=system,
        user=user,
    )
    # Provider return is not permission to attach an old answer to a newly
    # changed conversation or an owner whose role/consent has been revoked.
    if not is_current():
        if not authorized():
            return {"ok": False, "reason": "sales_ai_access_revoked"}
        return send("Черновик ИИ устарел. Откройте актуальную карточку лида.")
    if not (isinstance(out, dict) and out.get("ok")):
        return send("⚠️ ИИ сейчас недоступен. Результат запроса не подтверждён; автоматического повтора не будет." if receipt else "⚠️ ИИ сейчас недоступен.")
    analysis = sa.parse_analysis(str(out.get("text") or ""))
    note, event = sa.suggestion(lead, analysis)
    token = "ai_" + uuid4().hex[:24]
    note.update(ai_review_context=context, ai_review_token=token, ai_review_event=event)
    if receipt:
        note.update(ai_source_digest=receipt, ai_draft_reply=analysis["reply"])
    rows = [[(cs.EVENT_LABELS[event], f"cpm:sales-ev:{token}:{event}")]] if event else []
    rows.append([("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")])
    from application.business_flows import ladder as ld

    facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1", business_id=scope)
    steps, _ = ld.replay(facts if scope else [p for p in facts if not p.get("business_id")])
    offer = sa.verified_offer(steps, analysis)
    flag = (f"\n\n🪜 Подходящий шаг лестницы: {offer['title']}" if offer else "") + (
        "\n(контакты скрыты перед отправкой в ИИ)" if redacted else ""
    )
    text = f"🤖 {lead.name}: черновик ответа (не отправлен клиенту)\n\n{analysis['reply']}{flag}"
    if not is_current():
        if not authorized():
            return {"ok": False, "reason": "sales_ai_access_revoked"}
        return send("Черновик ИИ устарел. Откройте актуальную карточку лида.")
    return send(text, note, cp.markup(rows))

