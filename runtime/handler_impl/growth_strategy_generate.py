from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import asdict
from typing import Any

from execution.verification.evidence_types import delivery_evidence as _delivery_evidence
from execution.verification.evidence_types import evidence_status_is_positive
from runtime.execution.context import current_execution_business_id
from runtime.growth import GROWTH_PARTNERSHIP_VISIBILITY_NOTE, GrowthGoalV1, GrowthStrategyService
from runtime.ports.effects import EffectsPort

CANON_HANDLER_IMPLEMENTATION_OWNER = True
ACTION_NAME = "growth_strategy_generate@v1"


def _required_text(payload: dict[str, Any], key: str) -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise RuntimeError(f"{key.upper()}_REQUIRED")
    return value


def _business_id(payload: Mapping[str, Any]) -> str:
    business = str(payload.get("business_id") or current_execution_business_id() or "").strip()
    if not business:
        raise RuntimeError("BUSINESS_ID_REQUIRED")
    return business




def _proof_is_positive(proof: Mapping[str, Any] | None) -> bool:
    if not isinstance(proof, Mapping) or proof.get("verified") is False:
        return False
    return evidence_status_is_positive(proof.get("status")) or proof.get("verified") is True


def _generation_evidence(*, event_id: str, tenant_id: str, business_id: str, plan) -> dict[str, Any]:
    return {
        "source": "ledger",
        "verified": True,
        "status": "verified",
        "code": "growth_strategy_generation_recorded",
        "external_refs": [str(event_id)],
        "confidence": 1.0,
        "payload": {
            "tenant_id": str(tenant_id),
            "business_id": str(business_id),
            "hypothesis_ids": [str(h.hypothesis_id) for h in plan.top_hypotheses],
        },
    }


def handle_growth_strategy_generate(
    payload: dict[str, Any],
    effects: EffectsPort,
    env: Any,
    *,
    event_store: Any,
    llm: Any = None,
    track_event_type: str = ACTION_NAME,
) -> Any:
    body = dict(payload or {})
    tenant_id = _required_text(body, "tenant_id")
    business_id = _business_id(body)
    user_id = _required_text(body, "user_id")
    decision_id = str(env.decision.decision_id)
    correlation_id = str(env.decision.correlation_id)
    event_type = str(track_event_type or ACTION_NAME).strip() or ACTION_NAME

    goal = _parse_goal(body.get("goal") or {})
    n = int(body.get("n") or 8)
    model = str(body.get("model") or "")

    market_mode = isinstance(body.get("goal"), dict) and "market_evidence_id" in body["goal"]
    mature_mode = isinstance(body.get("goal"), dict) and "mature_qualification_fingerprint" in body["goal"]
    with ExitStack() as locks:
        if mature_mode:
            from application.business_flows.sales_ai import authorization_serialization
            from application.decisioning.authenticated_command import (
                current_growth_advisory_hint,
                durable_experiment_owner,
            )
            from application.lead.registry import commercial_cohort_serialization
            from contracts.action_budget import allowed_growth_advisory_command

            locks.enter_context(authorization_serialization(event_store, tenant_id, shared=True))
            locks.enter_context(commercial_cohort_serialization(event_store, tenant_id, business_id, shared=False))
            if not allowed_growth_advisory_command(ACTION_NAME, body) or not durable_experiment_owner(event_store, tenant_id, business_id, user_id):
                raise PermissionError("mature_strategy_owner_required")
            if current_growth_advisory_hint(event_store, tenant_id, business_id, body["goal"]) is None:
                raise ValueError("mature_funnel_evidence_insufficient_or_changed")
            service = GrowthStrategyService(event_store=event_store, llm=None, mature_fingerprint=body["goal"]["mature_qualification_fingerprint"])
        elif market_mode:
            market_id = body["goal"]["market_evidence_id"]
            from application.decisioning.authenticated_command import durable_experiment_owner
            from contracts.action_budget import allowed_growth_advisory_command
            from storage.evidence_wiring import build_canonical_evidence_store
            if not allowed_growth_advisory_command(ACTION_NAME, body) or not durable_experiment_owner(event_store, tenant_id, business_id, user_id):
                raise PermissionError("market_strategy_owner_required")
            record = build_canonical_evidence_store().get(tenant_id=tenant_id, evidence_id=str(market_id))
            if record is None or record.business_id != business_id:
                raise PermissionError("market_strategy_evidence_scope_invalid")
            selection = {key: body["goal"][key] for key in ("market_opportunity_id", "market_review_revision")}
            from core.growth.strategy.service import market_funnel_hypothesis
            hint = market_funnel_hypothesis(event_store, record, tenant_id=tenant_id, business_id=business_id, selection=selection)
            if hint is None or goal.constraints != (hint.action_hints["review_key"],):
                raise ValueError("market_funnel_evidence_insufficient_or_changed")
            service = GrowthStrategyService(event_store=event_store, llm=None, market_record=record, market_selection=selection)
        else:
            service = GrowthStrategyService(event_store=event_store, llm=llm)
        plan, completion_event_id = service.generate_backlog_with_proof(
            tenant_id=tenant_id,
            business_id=business_id,
            user_id=user_id,
            decision_id=decision_id,
            correlation_id=correlation_id,
            goal=goal,
            n=n,
            model=model,
        )
    generation_evidence = _generation_evidence(
        event_id=completion_event_id,
        tenant_id=tenant_id,
        business_id=business_id,
        plan=plan,
    )

    if market_mode or mature_mode:
        return {"ok": bool(completion_event_id), "status": "verified", "plan": asdict(plan), "completion_event_id": completion_event_id,
                "router_evidence": generation_evidence, "feedback": {"connector_snapshots": [generation_evidence]}}
    notification = effects.send_message(
        decision_id=decision_id,
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        business_id=business_id,
        user_id=user_id,
        text=_render_plan(plan, limit=max(0, min(8, n))),
        reply_markup=_menu_markup(),
        callback_query_id=body.get("callback_query_id"),
        critical=False,
        channel=str(body.get("channel") or "telegram"),
        channel_policy=(
            dict(body.get("channel_policy") or {})
            if isinstance(body.get("channel_policy"), Mapping)
            else None
        ),
        track_event_type=event_type,
        track_payload={
            "tenant_id": tenant_id,
            "business_id": business_id,
            "completion_event_id": completion_event_id,
            "hypothesis_count": len(plan.top_hypotheses),
            "canonical_action": ACTION_NAME,
        },
    )
    notification_evidence = _delivery_evidence(notification)
    notification_ok = bool(notification.get("ok")) if isinstance(notification, Mapping) else bool(notification)
    composite_ok = bool(
        completion_event_id
        and notification_ok
        and _proof_is_positive(notification_evidence)
    )

    return {
        "ok": composite_ok,
        "status": "verified" if composite_ok else "failed",
        "plan": plan,
        "completion_event_id": completion_event_id,
        "notification": notification,
        "router_evidence": generation_evidence if composite_ok else None,
        "feedback": {
            "connector_snapshots": [generation_evidence, notification_evidence]
            if composite_ok and notification_evidence is not None
            else []
        },
    }


def _parse_goal(data: dict[str, Any]) -> GrowthGoalV1:
    try:
        if not isinstance(data, dict):
            return GrowthGoalV1()
        base = GrowthGoalV1()
        return GrowthGoalV1(
            primary_stage=str(data.get("primary_stage") or base.primary_stage),  # type: ignore[arg-type]
            horizon_days=int(data.get("horizon_days") or base.horizon_days),
            kpi=str(data.get("kpi") or base.kpi),
            target_delta_pct=float(data.get("target_delta_pct") or base.target_delta_pct),
            constraints=tuple(data.get("constraints") or base.constraints),
        )
    except Exception:
        return GrowthGoalV1()


def _visible_hypotheses(plan, *, limit: int = 8):
    ranked = tuple(plan.top_hypotheses)
    visible = list(ranked[: max(0, int(limit))])
    if not visible or GROWTH_PARTNERSHIP_VISIBILITY_NOTE not in set(plan.notes):
        return tuple(visible)
    if any(hypothesis.channel == "partnerships" for hypothesis in visible):
        return tuple(visible)
    for hypothesis in ranked[len(visible) :]:
        if hypothesis.channel == "partnerships":
            visible[-1] = hypothesis
            break
    return tuple(visible)


def _render_plan(plan, *, limit: int = 8) -> str:
    signals = plan.signals
    lines = [
        "🧠 AI Growth Strategy — backlog гипотез",
        "",
        f"Сегодня: лиды={signals.leads_today}, spend={signals.spend_today_minor}, revenue={signals.revenue_today_minor}, profit={signals.profit_today_minor}",
        f"Retention: D1={signals.retention_d1_pct:.1f}%, D7={signals.retention_d7_pct:.1f}% | Конверсия lead→purchase={signals.conversion_lead_to_purchase_pct:.1f}%",
    ]
    if signals.top_channels:
        lines.append("Топ-каналы: " + ", ".join(signals.top_channels))
    lines.append("")
    for index, hypothesis in enumerate(_visible_hypotheses(plan, limit=limit), 1):
        lines.append(f"{index}) [{hypothesis.stage}/{('канал не выбран' if hypothesis.action_hints.get('channel_selection_required') else hypothesis.channel)}] {hypothesis.title}")
        if hypothesis.expected_impact:
            lines.append(f"   эффект: {hypothesis.expected_impact}")
        if hypothesis.mechanism:
            lines.append(f"   почему: {hypothesis.mechanism}")
        lines.append(
            f"   effort={hypothesis.effort}, risk={hypothesis.risk}, metric={hypothesis.metric}, horizon={hypothesis.horizon_days}d"
        )
        lines.append(f"   id={hypothesis.hypothesis_id}")
        lines.append("")
    lines.append("Дальше: открой backlog и прими/отклони гипотезы.")
    return "\n".join(lines).strip()


def _menu_markup() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "📋 Backlog", "callback_data": "growth:backlog"}],
            [{"text": "🔁 Сгенерировать ещё", "callback_data": "growth:generate"}],
        ]
    }
