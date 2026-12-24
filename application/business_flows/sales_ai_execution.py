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

    def review_markup(event, token):
        rows = [[(cs.EVENT_LABELS[event], f"cpm:sales-ev:{token}:{event}")]] if event else []
        return cp.markup([*rows, [("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")]])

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

    def persist(fact):
        fact.update(tenant_id=tenant_id, business_id=scope or "", user_id=str(body["user_id"]))
        recorded = effects.track_event(decision_id=decision.decision_id, correlation_id=decision.correlation_id,
            user_id=fact["user_id"], event_type="sales_pipeline@v1", payload=fact)
        return isinstance(recorded, dict) and recorded.get("ok") is True and fact in read_context()[1]

    consent, facts, provider, context, current = read_context()
    def is_current():
        return bool(context and authorized() and read_context()[3] == context)

    def stale():
        return send("Черновик ИИ устарел. Откройте актуальную карточку лида.") if authorized() else {"ok": False, "reason": "sales_ai_access_revoked"}

    if current is None or not is_current():
        return stale()
    lead = current
    settings = sa.scoped_settings(consent, scope)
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
    if not is_current():
        return send("Запрос ИИ устарел. Запрос не отправлен.")
    out = effects.marketing_llm_complete(
        decision_id=str(decision.decision_id),
        correlation_id=str(decision.correlation_id),
        admin_id=str(body.get("user_id") or "owner"),
        system=system,
        user=user,
    )
    # Provider return is not permission to attach an old answer to a newly
    # changed conversation or an owner whose role/consent has been revoked.
    if not is_current():
        return stale()
    if not (isinstance(out, dict) and out.get("ok")):
        return send("⚠️ ИИ сейчас недоступен. Результат запроса не подтверждён; автоматического повтора не будет." if receipt else "⚠️ ИИ сейчас недоступен.")
    analysis = sa.parse_analysis(str(out.get("text") or ""))
    from application.business_flows import ladder as ld
    from application.business_flows import sales_orchestration as so

    ladder_facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1", business_id=scope)
    steps, _ = ld.replay(ladder_facts if scope else [p for p in ladder_facts if not p.get("business_id")])
    note, event = sa.suggestion(lead, analysis)
    advice = so.advise(lead, analysis, steps)
    if advice["handoff"] and not lead.handoff_open:
        event = "handoff"  # an owner button, as every other stage change
    note["sales_plan"] = advice
    token = "ai_" + uuid4().hex[:24]
    note.update(ai_review_context=context, ai_review_token=token, ai_review_event=event)
    if receipt:
        note.update(ai_source_digest=receipt, ai_draft_reply=analysis["reply"])
    offer = sa.verified_offer(steps, analysis) or advice["offer"]
    flag = f"\n\n➡️ Следующий шаг: {so.ACTION_LABELS[advice['action']]}" + (
        f" ({so.HANDOFF_LABELS[advice['handoff']]})" if advice["handoff"] else "") + (f"\n\n🪜 Подходящий шаг лестницы: {offer['title']}" if offer else "") + (
        "\n(контакты скрыты перед отправкой в ИИ)" if redacted else ""
    ) + (f"\nОтправить свой вариант: /lead_followup {lead.lead_id} | 1 | текст" if advice["action"] not in {"noop", "human_handoff"} else "")
    text = f"🤖 {lead.name}: черновик ответа (не отправлен клиенту)\n\n{analysis['reply']}{flag}"
    if not is_current():
        return stale()
    if receipt and not persist(note):
        return send("Черновик ИИ не подтверждён в журнале. Повтор автоматически не отправляется.")
    return send(text, None if receipt else note, review_markup(event, token)) if is_current() else stale()

