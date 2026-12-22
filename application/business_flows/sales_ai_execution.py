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


def draft_reply(send, body, effects, st, arg, *, decision, tenant_id, event_store, idempotency_path=None):
    """/lead_ai N | текст клиента -> draft reply note + optional stage button (never sent to the customer)."""
    from application.business_flows import cockpit as cp
    from application.business_flows import cockpit_sales as cs
    ref, sep, text = (x.strip() for x in arg.partition("|"))
    lead = sl.pick(st, ref)
    scope = str(body.get("business_id") or "") or None
    settings = sa.scoped_settings(projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="business_admin@v1"), scope)
    provider = env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()
    try:
        mode = sa.egress_permit(settings, provider)
    except PermissionError as exc:
        return send(f"🔒 {exc}")
    receipt = ""
    if not sep:
        facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="sales_pipeline@v1", business_id=scope)
        facts = facts if scope else [p for p in facts if not p.get("business_id")]
        text, receipt = sa.latest_customer_evidence(facts, lead.lead_id)
        if not text or not receipt:
            return send("Последнего доступного сообщения клиента нет. Введите текст: /lead_ai ID | сообщение.")
        cached = sa.prior_source_draft(facts, lead.lead_id, receipt)
        if cached:
            return send(f"🤖 {lead.name}: уже сохранённый черновик (не отправлен клиенту)\n\n{cached}",
                        None, cp.markup([[("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")]]))
    clean, redacted = sa.prepare_text(text, mode=mode)
    system, user = sa.prompt(lead, clean)
    if receipt and not reserve_source_draft(idempotency_path, tenant_id, scope, lead.lead_id, receipt):
        return send("Запрос черновика уже зарезервирован либо журнал недоступен. Повтор автоматически не отправляется. Проверьте карточку лида.")
    # Re-read the same business's current consent before the existing
    # provider effect. A change cannot authorize this previously planned call.
    if settings != sa.scoped_settings(projection.flow_payloads(event_store, tenant_id=tenant_id,
            event_type="business_admin@v1"), scope):
        return send("Настройки ИИ изменились. Запрос не отправлен.")
    dec = decision
    out = effects.marketing_llm_complete(
        decision_id=str(dec.decision_id),
        correlation_id=str(dec.correlation_id),
        admin_id=str(body.get("user_id") or "owner"),
        system=system,
        user=user,
    )
    if not (isinstance(out, dict) and out.get("ok")):
        return send("⚠️ ИИ сейчас недоступен, попробуйте позже.")
    analysis = sa.parse_analysis(str(out.get("text") or ""))
    note, event = sa.suggestion(lead, analysis)
    if receipt:
        note.update(ai_source_digest=receipt, ai_draft_reply=analysis["reply"])
    rows = [[(cs.EVENT_LABELS[event], f"cpm:sales-ev:{lead.lead_id}:{event}")]] if event else []
    rows.append([("💬 Карточка лида", f"cpm:sales-lead:{lead.lead_id}")])
    from application.business_flows import ladder as ld

    facts = projection.flow_payloads(event_store, tenant_id=tenant_id, event_type="offer_ladder@v1", business_id=scope)
    steps, _ = ld.replay(facts if scope else [p for p in facts if not p.get("business_id")])
    offer = sa.verified_offer(steps, analysis)
    flag = (f"\n\n🪜 Подходящий шаг лестницы: {offer['title']}" if offer else "") + (
        "\n(контакты скрыты перед отправкой в ИИ)" if redacted else ""
    )
    text = f"🤖 {lead.name}: черновик ответа (не отправлен клиенту)\n\n{analysis['reply']}{flag}"
    return send(text, note, cp.markup(rows))

