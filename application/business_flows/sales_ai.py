"""Sales AI copilot for a lead (port of ClientPlatform sales_ai_orchestration/policy, in-process).

Pure policy around one LLM call that the executor makes through the existing
``marketing_llm_complete`` transport. Hard limits kept from the donor:
* only Russian providers (YandexGPT / GigaChat) may receive customer text;
* the owner enables it (``/setting sales_ai = on``); ``sales_ai_mode`` = redacted (default) | standard | no_cloud;
* the model only *suggests*: conservative milestones (need / qualified) and a draft reply,
  stored as a ``lead_note``; nothing is sent to the customer and payment/loss are never inferred.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from application.business_flows import sales as sl
from core.llm.redaction import redact_text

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
    '"negative_sentiment": bool, "pricing_exception": bool, "recommended_offer_kind": "none|diagnostic|audit|implementation|recurring", "reply": "черновик ответа на русском, вежливо на Вы, без цен и ссылок"}'
)


SALES_AI_SETTINGS = frozenset({"sales_ai", "sales_ai_mode"})


def scoped_settings(facts: list[dict[str, Any]], business_id: str | None) -> dict[str, str]:
    """The existing durable setting facts are the only consent source."""
    return {str(p["key"]): str(p["value"]) for p in facts if p.get("step") == "setting_set"
            and p.get("key") in SALES_AI_SETTINGS and str(p.get("business_id") or "") == (business_id or "")}


def capture_context(facts: list[dict[str, Any]], scope: str | None, provider: str) -> str:
    """The consent receipt at inbound; no historical text may be authorized retroactively."""
    try:
        egress_permit(scoped_settings(facts, scope), provider)
    except PermissionError:
        return ""
    history = [(p["key"], p["value"]) for p in facts if p.get("step") == "setting_set"
               and p.get("key") in SALES_AI_SETTINGS and str(p.get("business_id") or "") == (scope or "")]
    return hashlib.sha256(json.dumps([scope or "", provider, history], separators=(",", ":")).encode()).hexdigest()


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


def latest_customer_excerpt(facts: list[dict[str, Any]], lead_id: str) -> str:
    """Never use owner notes, another lead, or a previous opted-out message."""
    return latest_customer_evidence(facts, lead_id)[0]


def review_context(lead: sl.Lead, facts: list[dict[str, Any]], consent_facts: list[dict[str, Any]],
                   scope: str | None, provider: str) -> str:
    """Bind the owner review to the consent history and current lead evidence.

    Re-enabling the same consent has a new history; it cannot reauthorize an
    old draft or button. Only an opaque digest is stored with the draft.
    """
    consent = [(p["key"], p["value"]) for p in consent_facts if p.get("step") == "setting_set"
               and p.get("key") in SALES_AI_SETTINGS and str(p.get("business_id") or "") == (scope or "")]
    text, receipt = latest_customer_evidence(facts, lead.lead_id, capture=capture_context(consent_facts, scope, provider))
    transitions = [(p.get("step"), p.get("event"), p.get("dedupe_key")) for p in facts
                   if p.get("lead_id") == lead.lead_id and p.get("step") in
                   ("lead_added", "lead_event", "lead_reopened", "lead_inbound")]
    material = [scope or "", provider, consent, lead.lead_id, lead.stage.value, lead.handoff_open,
                lead.assignee, lead.customer_id, lead.source, lead.provider_account_id, lead.conversation_ref,
                text, receipt, transitions]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def prior_source_draft(facts: list[dict[str, Any]], lead_id: str, receipt: str, context: str) -> dict[str, Any]:
    latest = next((f for f in reversed(facts) if f.get("step") == "lead_note"
                   and f.get("lead_id") == lead_id and f.get("ai_review_token")), {})
    return latest if receipt and latest.get("ai_source_digest") == receipt and latest.get("ai_review_context") == context else {}


def triage_status(lead: sl.Lead, facts: list[dict[str, Any]], consent: list[dict[str, Any]], scope: str, provider: str) -> str:
    """Live owner queue projection; no model, no queue dispatcher, no historical consent fallback."""
    scoped = [p for p in facts if str(p.get("business_id") or "") == scope]
    _, receipt = latest_customer_evidence(scoped, lead.lead_id, capture=capture_context(consent, scope, provider))
    if not receipt or lead.stage in (sl.Stage.WON, sl.Stage.LOST):
        return ""
    if prior_source_draft(scoped, lead.lead_id, receipt, review_context(lead, scoped, consent, scope, provider)):
        return "черновик сохранён — открыть и проверить"
    previous = [p for p in scoped if p.get("lead_id") == lead.lead_id and p.get("ai_source_digest") == receipt]
    if any(p.get("ai_review_token") for p in previous):
        return "черновик уже получен — повтор не запускается"
    return "требуется сверка — повтора нет" if any(p.get("step") == "ai_triage_attempt" for p in previous) else "новое сообщение — ждёт Вашего решения"


def review_args(args: tuple[str, ...], facts: list[dict[str, Any]], consent_facts: list[dict[str, Any]],
                scope: str | None, provider: str) -> tuple[str, str]:
    """Resolve only a current, server-persisted AI recommendation; no model action."""
    if len(args) != 2 or not re.fullmatch(r"ai_[0-9a-f]{24}", args[0]):
        raise ValueError("Черновик ИИ устарел. Откройте актуальную карточку лида.")
    scoped = facts if scope else [p for p in facts if not p.get("business_id")]
    matches = [p for p in scoped if p.get("step") == "lead_note" and p.get("ai_review_token") == args[0]
               and str(p.get("business_id") or "") == (scope or "")]
    if len(matches) == 1:
        draft = matches[0]
        latest = next((p for p in reversed(scoped) if p.get("step") == "lead_note"
                       and p.get("lead_id") == draft.get("lead_id") and p.get("ai_review_token")), None)
        lead = sl.replay(scoped).leads.get(str(draft.get("lead_id") or "")) if latest == draft else None
        try:
            egress_permit(scoped_settings(consent_facts, scope), provider)
        except PermissionError:
            lead = None
        if (lead is not None and args[1] in ("need", "qualified", "handoff")
                and draft.get("ai_review_event") == args[1]
                and draft.get("ai_review_context") == review_context(lead, scoped, consent_facts, scope, provider)):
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
    optional = {"recommended_offer_kind", "pricing_exception"}
    required = {"intent", "reply", "need_is_specific", "purchase_intent_explicit",
                "explicit_human_request", "sensitive_context", "negative_sentiment",
                "purchase_readiness", "confidence"}
    if not required <= d.keys() or d.keys() - required - optional:
        raise ValueError("ответ ИИ: недопустимые поля")
    if not isinstance(d["reply"], str):
        raise ValueError("ответ ИИ: черновик не текст")
    reply = " ".join(d["reply"].split())
    if not reply:
        raise ValueError("ответ ИИ без черновика")
    out = {
        k: _flag(d, k)
        for k in (
            "need_is_specific",
            "purchase_intent_explicit",
            "explicit_human_request",
            "sensitive_context",
            "negative_sentiment",
            "pricing_exception",
        )
    }
    out |= {k: _unit(d, k) for k in ("purchase_readiness", "confidence")}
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
