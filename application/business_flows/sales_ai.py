"""Consent-bound Sales AI advisory; only suggestions, never customer delivery or payment inference."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from application.business_flows import sales as sl
from core.llm.redaction import redact_text
from shared.env_access import env_str

CANON_SALES_AI = True
RUSSIAN_PROVIDERS = frozenset({"yandexgpt", "gigachat"})
MODES = ("redacted", "standard", "no_cloud")
MAX_TEXT = 2000
MAX_REPLY = 600
_HANDLE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{5,32}\b")
_URL = re.compile(r"(?i)https?://\S+")
OFFER_KINDS = ("none", "diagnostic", "audit", "implementation", "recurring")
INTENTS = ("service_interest", "pricing", "booking", "question", "objection", "other")
SYSTEM = (
    "Вы помощник владельца малого бизнеса в переписке с клиентом. Ответьте строго JSON без пояснений: "
    '{"intent": один из ' + "|".join(INTENTS) + ', "need_is_specific": bool, "purchase_intent_explicit": bool, '
    '"purchase_readiness": 0..1, "confidence": 0..1, "explicit_human_request": bool, "sensitive_context": bool, '
    '"negative_sentiment": bool, "recommended_offer_kind": "none|diagnostic|audit|implementation|recurring", "reply": "черновик ответа на русском, вежливо на Вы, без цен и ссылок"}'
)


SALES_AI_SETTINGS = frozenset({"sales_ai", "sales_ai_mode"})


def provider_key():
    return env_str("MARKETING_LLM_PROVIDER", env_str("LLM_PROVIDER", "")).strip().casefold()


def provider_target(provider: str) -> str:
    from runtime.llm import marketing_target_fingerprint, resolve_runtime_llm_settings

    if provider not in RUSSIAN_PROVIDERS:
        return ""
    try:
        name, url, _, model, _ = resolve_runtime_llm_settings(provider=provider, read_value=lambda key, default: env_str(key, default))
        return marketing_target_fingerprint(name, url, model)
    except (ValueError, RuntimeError):
        return ""


def authorization_serialization(store, tenant_id, *, shared=False):
    return store.serialized_effect("sales-ai-authorization:" + str(tenant_id), shared=shared)


def consent_serialization(store, tenant_id, scope):
    return store.serialized_effect("sales-ai-consent:" + json.dumps([tenant_id, scope or ""], separators=(",", ":")))


def read_snapshot(store, tenant_id, scope):
    from application.business_flows.projection import flow_rows
    return tuple(_scope([p for _, p in flow_rows(store, tenant_id=tenant_id, event_type=kind, business_id=scope or None, strict=True)], scope)
                 for kind in ("sales_pipeline@v1", "business_admin@v1"))


def _scope(facts, business_id):
    return [p for p in facts if str(p.get("business_id") or "") == (business_id or "")]


def consent_history(facts, business_id):
    return [(str(p["key"]), str(p["value"])) for p in _scope(facts, business_id)
            if p.get("step") == "setting_set" and p.get("key") in SALES_AI_SETTINGS]


def scoped_settings(facts: list[dict[str, Any]], business_id: str | None) -> dict[str, str]:
    return dict(consent_history(facts, business_id))


def latest_consent_setting(facts, scope, key):
    return next((p for p in reversed(_scope(facts, scope)) if p.get("step") == "setting_set" and p.get("key") == key), {})


def consent_target(facts, scope):
    setting = latest_consent_setting(facts, scope, "sales_ai")
    return setting.get("ai_consent_target") if setting.get("ai_consent_epoch") else None


def capture_context(facts: list[dict[str, Any]], scope: str | None, provider: str, *, target: str | None = None) -> str:
    """Only consent for the exact target at inbound authorizes that historical source."""
    target = provider_target(provider) if target is None else target
    if not target or target != consent_target(facts, scope):
        return ""
    history = consent_history(facts, scope)
    try:
        egress_permit(dict(history), provider)
    except PermissionError:
        return ""
    return hashlib.sha256(json.dumps([scope or "", provider, target, latest_consent_setting(facts, scope, "sales_ai")["ai_consent_epoch"], history], separators=(",", ":")).encode()).hexdigest()


def eligible(lead: sl.Lead) -> bool:
    return not lead.followup_suppressed and lead.stage not in (sl.Stage.WON, sl.Stage.LOST)


def normalize_setting(key: str, value: str) -> str:
    value = value.strip().casefold()
    if key == "sales_ai" and value in {"on", "1", "true", "off", "0", "false"}:
        return "on" if value in {"on", "1", "true"} else "off"
    if key == "sales_ai_mode" and value in MODES:
        return value
    raise ValueError("sales_ai: on | off; sales_ai_mode: redacted | standard | no_cloud")


def latest_customer_evidence(facts: list[dict[str, Any]], lead_id: str, *, capture: str | None = None) -> tuple[str, str]:
    """The latest inbound only, with an opaque receipt bound to this lead."""
    for fact in reversed(facts):
        if fact.get("step") == "lead_inbound" and fact.get("lead_id") == lead_id:
            if capture is not None and (not capture or fact.get("ai_capture_context") != capture):
                return "", ""
            note = str(fact.get("note") or "")
            key = str(fact.get("dedupe_key") or "")
            digest = hashlib.sha256(f"{lead_id}:{key}".encode()).hexdigest() if key else ""
            return (note.removeprefix("💬 ").strip() if note.startswith("💬 ") else ""), digest
    return "", ""


def review_context(lead: sl.Lead, facts: list[dict[str, Any]], consent_facts: list[dict[str, Any]],
                   scope: str | None, provider: str, *, target: str | None = None) -> str:
    """Bind review to consent history and current lead evidence, including re-enabling consent."""
    capture = capture_context(consent_facts, scope, provider, target=target)
    if not capture or not eligible(lead):
        return ""
    facts = _scope(facts, scope)
    text, receipt = latest_customer_evidence(facts, lead.lead_id, capture=capture)
    transitions = [(p.get("step"), p.get("event"), p.get("dedupe_key")) for p in facts
                   if p.get("lead_id") == lead.lead_id and p.get("step") in
                   ("lead_added", "lead_event", "lead_reopened", "lead_inbound")]
    material = [scope or "", capture, lead.lead_id, lead.stage.value, lead.handoff_open,
                lead.assignee, lead.customer_id, lead.source, lead.provider_account_id, lead.conversation_ref,
                text, receipt, transitions]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def prior_source_draft(facts, lead_id, receipt, context):
    latest = next((f for f in reversed(facts) if f.get("step") == "lead_note"
                   and f.get("lead_id") == lead_id and f.get("ai_review_token")), {})
    return latest if context and (receipt is None or latest.get("ai_source_digest") == receipt) and latest.get("ai_review_context") == context else {}


def current_review(lead, facts, consent, scope, provider):
    return prior_source_draft(_scope(facts, scope), lead.lead_id, None,
                              review_context(lead, facts, consent, scope, provider))


def triage_status(lead: sl.Lead, facts: list[dict[str, Any]], consent: list[dict[str, Any]], scope: str, provider: str) -> str:
    scoped = _scope(facts, scope)
    _, receipt = latest_customer_evidence(scoped, lead.lead_id, capture=capture_context(consent, scope, provider))
    if not receipt or not eligible(lead):
        return ""
    if prior_source_draft(scoped, lead.lead_id, receipt, review_context(lead, scoped, consent, scope, provider)):
        return "черновик сохранён — открыть и проверить"
    previous = [p for p in scoped if p.get("lead_id") == lead.lead_id and p.get("ai_source_digest") == receipt]
    if any(p.get("ai_review_token") for p in previous):
        return "черновик уже получен — повтор не запускается"
    return "требуется сверка — повтора нет" if any(p.get("step") == "ai_triage_attempt" for p in previous) else "новое сообщение — ждёт Вашего решения"


def customer_bound(store, tenant, scope, customer_id, lead):
    from crm.customer_registry import CustomerRegistry

    try:
        return bool(lead and lead.customer_id and scope and customer_id and CustomerRegistry.active_identity_owner(store, tenant_id=tenant, business_id=scope, channel=lead.source, external_subject=lead.customer_id, provider_account_id=lead.provider_account_id or (None if lead.source == "telegram" else "")) == customer_id)
    except (LookupError, ValueError, RuntimeError):
        return False


def source_coordinates(store, tenant, scope, customer_id, lead, facts, consent, provider):
    if not lead or not eligible(lead) or not customer_bound(store, tenant, scope, customer_id, lead):
        return None
    text, receipt = latest_customer_evidence(facts, lead.lead_id, capture=capture_context(consent, scope, provider))
    context = review_context(lead, facts, consent, scope, provider)
    return {"lead_id":lead.lead_id,"customer_id":customer_id,"source_digest":receipt,"review_context":context} if text and receipt and context else None


def current_source_draft(store, tenant, scope, coordinates):
    facts, consent = read_snapshot(store, tenant, scope)
    lead, provider = sl.replay(facts).leads.get(coordinates["lead_id"]), provider_key()
    if source_coordinates(store, tenant, scope, coordinates["customer_id"], lead, facts, consent, provider) != coordinates:
        return None
    return prior_source_draft(facts, coordinates["lead_id"], coordinates["source_digest"], coordinates["review_context"])

def review_args(args: tuple[str, ...], facts: list[dict[str, Any]], consent_facts: list[dict[str, Any]],
                scope: str | None, provider: str) -> tuple[str, str]:
    """Accept only the current server-persisted recommendation, never a caller-supplied event."""
    if len(args) == 2 and re.fullmatch(r"ai_[0-9a-f]{24}", args[0]) and args[1] in ("need", "qualified", "handoff"):
        scoped = _scope(facts, scope)
        matches = [p for p in scoped if p.get("step") == "lead_note" and p.get("ai_review_token") == args[0]]
        if len(matches) == 1:
            draft = matches[0]
            lead = sl.replay(scoped).leads.get(str(draft.get("lead_id") or ""))
            if lead and draft.get("ai_review_event") == args[1] and current_review(lead, scoped, consent_facts, scope, provider) == draft:
                return lead.lead_id, args[1]
    raise ValueError("Черновик ИИ устарел. Откройте актуальную карточку лида.")


def egress_permit(settings: dict[str, str], provider: str) -> str:
    """Donor sales_ai_analysis_egress_permit: returns data mode or raises PermissionError."""
    if settings.get("sales_ai", "off").strip().casefold() not in ("on", "1", "true"):
        raise PermissionError("ИИ-помощник продаж выключен: /setting sales_ai = on")
    if str(provider or "").strip().casefold() not in RUSSIAN_PROVIDERS:
        raise PermissionError("ИИ-помощник работает только с YandexGPT или GigaChat (LLM_PROVIDER)")
    mode = settings.get("sales_ai_mode", "redacted").strip().casefold()
    if mode not in MODES:
        raise PermissionError("sales_ai_mode: redacted | standard | no_cloud")
    if mode == "no_cloud":
        raise PermissionError("Передача текста клиента в облако запрещена (sales_ai_mode = no_cloud)")
    return mode


def prepare_text(text: str, *, mode: str) -> tuple[str, bool]:
    """Donor prepare_sales_ai_text: normalise, bound, redact contacts unless standard."""
    if mode not in ("standard", "redacted"):
        raise PermissionError("sales_ai_egress_mode_denied")
    normalized = " ".join(str(text or "").replace("\x00", " ").split())
    if not normalized:
        raise ValueError("текст клиента пуст")
    if mode == "standard":
        return normalized[:MAX_TEXT], False
    out = _URL.sub("[URL]", _HANDLE.sub("[HANDLE]", redact_text(normalized).text))
    return out[:MAX_TEXT], out != normalized


def prompt(lead: sl.Lead, text: str) -> tuple[str, str]:
    return SYSTEM, f"Стадия сделки: {sl.LABELS[lead.stage]}\nСообщение клиента: {text}"


def _flag(d: dict[str, Any], k: str) -> bool:
    v = d.get(k, False)
    if not isinstance(v, bool):
        raise ValueError(f"ответ ИИ: {k} не bool")
    return v


def _unit(d: dict[str, Any], k: str) -> float:
    v = d.get(k, 0)
    if isinstance(v, bool) or not isinstance(v, int | float) or not 0 <= v <= 1:
        raise ValueError(f"ответ ИИ: {k} вне 0..1")
    return float(v)


def parse_analysis(raw: str) -> dict[str, Any]:
    """Strict bounded analysis; anything malformed fails closed."""
    s = str(raw or "").strip()
    s = s[s.find("{") : s.rfind("}") + 1] if "{" in s else s
    try:
        d = json.loads(s)
    except ValueError as exc:
        raise ValueError("ответ ИИ не JSON") from exc
    if not isinstance(d, dict) or d.get("intent") not in INTENTS:
        raise ValueError("ответ ИИ: неизвестный intent")
    flags = ("need_is_specific", "purchase_intent_explicit", "explicit_human_request", "sensitive_context", "negative_sentiment")
    scores = ("purchase_readiness", "confidence")
    required = {"intent", "reply", *flags, *scores}
    if not required <= d.keys() or d.keys() - required - {"recommended_offer_kind"}:
        raise ValueError("ответ ИИ: недопустимые поля")
    if not isinstance(d["reply"], str):
        raise ValueError("ответ ИИ: черновик не текст")
    reply = " ".join(d["reply"].split())
    if not reply:
        raise ValueError("ответ ИИ без черновика")
    out = {k: _flag(d, k) for k in flags} | {k: _unit(d, k) for k in scores}
    out["intent"] = d["intent"]
    kind = str(d.get("recommended_offer_kind") or "none").strip().casefold()
    out["recommended_offer_kind"] = kind if kind in OFFER_KINDS else "none"
    out["reply"] = _URL.sub("", reply)[:MAX_REPLY].strip()
    if not out["reply"]:
        raise ValueError("ответ ИИ без черновика")
    return out


def milestones(a: dict[str, Any]) -> tuple[str, ...]:
    """Donor validated_sales_ai_milestones: AI may only assert need / qualification, conservatively."""
    if a["confidence"] < 0.90 or a["explicit_human_request"] or a["sensitive_context"] or a["negative_sentiment"]:
        return ("handoff",) if a["explicit_human_request"] or a["sensitive_context"] else ()
    out = []
    if a["need_is_specific"] and a["intent"] in ("service_interest", "pricing", "booking"):
        out.append("need")
        if a["purchase_intent_explicit"] and a["purchase_readiness"] >= 0.75:
            out.append("qualified")
    return tuple(out)


def suggestion(lead: sl.Lead, a: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """lead_note fact with the draft + at most one legal next event for an owner button."""
    legal = None
    for ev in milestones(a):
        if ev == "handoff":
            legal = None if lead.handoff_open else ev
            break
        try:
            if sl.reduce(lead.stage, ev) != lead.stage:
                legal = ev  # one legal step forward only; skips are refused by the shared reducer
                break
        except ValueError:
            continue
    note = {"step": "lead_note", "lead_id": lead.lead_id, "text": ("🤖 Черновик: " + a["reply"])[:300]}
    return note, legal


def verified_offer(steps: list[Any], a: dict[str, Any]) -> dict[str, Any] | None:
    """Donor _resolve_verified_offer: the first owner ladder step of the model's suggested kind whose
    evidence threshold the readiness meets. The model never invents an offer or a price."""
    kind = a.get("recommended_offer_kind", "none")
    if kind == "none":
        return None
    for s in sorted(steps, key=lambda x: (x.position, x.step_id)):
        if s.kind == kind and s.min_score <= float(a.get("purchase_readiness", 0)):
            return {"title": s.title, "step_id": s.step_id, "kind": s.kind}
    return None


__all__ = [
    "CANON_SALES_AI",
    "RUSSIAN_PROVIDERS",
    "egress_permit",
    "milestones",
    "parse_analysis",
    "prepare_text",
    "prompt",
    "suggestion",
    "verified_offer",
]
