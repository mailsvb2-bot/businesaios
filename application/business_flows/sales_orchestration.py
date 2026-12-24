"""Next sales step from one AI analysis (port of donor sales_orchestration, sales_handoff and plan_sales_action).

Pure advice inside ``sales_ai_execution.draft_reply``: a handoff signal, one next action and the matching owner ladder
step. It never changes a stage and never sends: the owner presses the stage button or approves a reply with
``/lead_followup``, which is the only path to the customer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from application.business_flows import ladder as ld
from application.business_flows import sales as sl

CONFIDENCE_THRESHOLD = 0.72
# donor stage -> action; bai-port stages are finer (NEED_KNOWN / OFFER_PRESENTED), mapped to nearest donor stage.
_STAGE_ACTION = {
    sl.Stage.ENGAGED: "ask_qualification",
    sl.Stage.NEED_KNOWN: "ask_qualification",
    sl.Stage.QUALIFIED: "present_offer",
    sl.Stage.OFFER_PRESENTED: "present_offer",
    sl.Stage.CHECKOUT: "checkout_followup",
}


@dataclass(frozen=True)
class HandoffSignal:
    reason: str
    severity: str
    summary: str


def _confidence(value: float) -> float:
    c = float(value)
    if not math.isfinite(c):
        raise ValueError("model_confidence must be finite")
    return max(0.0, min(c, 1.0))


def evaluate_handoff(
    *,
    model_confidence: float,
    explicit_human_request: bool = False,
    sensitive_context: bool = False,
    pricing_exception: bool = False,
    negative_sentiment: bool = False,
    failed_attempts: int = 0,
) -> HandoffSignal | None:
    """Operational handoff signal; never contacts staff directly. Donor priority order."""
    for name, v in (
        ("explicit_human_request", explicit_human_request),
        ("sensitive_context", sensitive_context),
        ("pricing_exception", pricing_exception),
        ("negative_sentiment", negative_sentiment),
    ):
        if not isinstance(v, bool):
            raise ValueError(f"{name} must be a boolean")
    conf = _confidence(model_confidence)
    if isinstance(failed_attempts, bool) or not isinstance(failed_attempts, int) or failed_attempts < 0:
        raise ValueError("failed_attempts must be a non-negative integer")
    if sensitive_context:
        return HandoffSignal("sensitive_context", "urgent", "Sensitive or regulated context requires a human.")
    if explicit_human_request:
        return HandoffSignal("explicit_request", "high", "The customer explicitly requested a human.")
    if pricing_exception:
        return HandoffSignal("pricing_exception", "high", "The request falls outside the approved pricing/offer path.")
    if failed_attempts >= 2:
        return HandoffSignal("repeated_failure", "high", "Automation failed repeatedly; preserve context and hand off.")
    if negative_sentiment:
        return HandoffSignal("negative_sentiment", "normal", "Negative sentiment warrants human review.")
    if conf < CONFIDENCE_THRESHOLD:
        return HandoffSignal("low_confidence", "normal", "Model confidence is below the sales automation threshold.")
    return None


def plan_action(
    lead: sl.Lead,
    *,
    model_confidence: float,
    unanswered_inbound: bool = False,
    explicit_human_request: bool = False,
    sensitive_context: bool = False,
) -> tuple[str, str]:
    """Fail-closed next action (kind, rationale). Contact basis: inbound (has customer_id) or owner-entered."""
    conf = _confidence(model_confidence)
    if lead.stage in (sl.Stage.WON, sl.Stage.LOST):
        return "noop", "lead_is_closed"
    if explicit_human_request or sensitive_context or conf < CONFIDENCE_THRESHOLD:
        why = (
            "explicit_human_request"
            if explicit_human_request
            else "sensitive_context"
            if sensitive_context
            else "low_model_confidence"
        )
        return "human_handoff", why
    if lead.followup_suppressed:
        return "noop", "no_contact_basis"
    basis = "inbound" if lead.customer_id else "owner_entered"
    if unanswered_inbound:
        kind = "respond"
    elif lead.stage == sl.Stage.DISCOVERED:
        kind = "respond" if basis == "inbound" else "ask_qualification"
    else:
        kind = _STAGE_ACTION.get(lead.stage, "noop")
    return kind, f"stage:{lead.stage.value};basis:{basis}"


ACTION_LABELS = {"respond": "ответить клиенту", "ask_qualification": "уточнить потребность", "present_offer": "предложить подходящий вариант",
                 "checkout_followup": "помочь завершить запись или оплату", "human_handoff": "передать человеку", "noop": "ничего не делать"}
HANDOFF_LABELS = {"sensitive_context": "чувствительная тема", "explicit_request": "клиент просит человека", "pricing_exception": "вопрос вне обычных цен",
                  "repeated_failure": "сообщения клиенту не доходят", "negative_sentiment": "клиент недоволен", "low_confidence": "ИИ не уверен"}


def advise(lead: sl.Lead, analysis: dict[str, Any], steps: list[ld.Step] = ()) -> dict[str, Any]:
    """{action, rationale, handoff, severity, offer}; the offer is an owner ladder step, never an invention of the model."""
    signal = None if lead.stage in (sl.Stage.WON, sl.Stage.LOST) else evaluate_handoff(
        model_confidence=analysis["confidence"], explicit_human_request=analysis["explicit_human_request"],
        sensitive_context=analysis["sensitive_context"], negative_sentiment=analysis["negative_sentiment"],
        pricing_exception=analysis.get("pricing_exception", False), failed_attempts=lead.followup_attempts)
    action, why = plan_action(lead, model_confidence=analysis["confidence"])
    if signal is not None:
        action, why = "human_handoff", f"handoff:{signal.reason}"
    found = ld.candidates(list(steps), evidence_score=analysis["purchase_readiness"]) if action not in {"noop", "human_handoff"} else []
    return {"action": action, "rationale": why, "handoff": signal.reason if signal else "", "severity": signal.severity if signal else "",
            "offer": {"title": found[0].title, "step_id": found[0].step_id, "kind": found[0].kind} if found else None}


__all__ = ["ACTION_LABELS", "HANDOFF_LABELS", "HandoffSignal", "advise", "evaluate_handoff", "plan_action"]
