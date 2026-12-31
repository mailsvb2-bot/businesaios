from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from typing import Any

from contracts.action_budget import owner_growth_review_key
from core.events.log import EventLog
from core.tenancy.scope import TenantScope

from .contracts import GrowthGoalV1, GrowthHypothesisV1, GrowthSignalV1, StrategyPlanV1
from .event_types import GROWTH_STRATEGY_GENERATED, GROWTH_STRATEGY_PLAN_MANIFEST

_MANIFEST_NAMESPACE = uuid.UUID("8095423c-7bcf-4a5c-987d-8cc27a721137")


def _manifest_event_id(*, tenant_id: str, business_id: str, decision_id: str) -> str:
    business = str(business_id or "").strip()
    if not business:
        raise ValueError("BUSINESS_ID_REQUIRED")
    return str(
        uuid.uuid5(
            _MANIFEST_NAMESPACE,
            f"businesaios:growth-plan:{tenant_id}:{business}:{decision_id}",
        )
    )


def _decode_goal(raw: object) -> GrowthGoalV1:
    data = dict(raw or {}) if isinstance(raw, dict) else {}
    data["constraints"] = tuple(str(item) for item in data.get("constraints") or ())
    return GrowthGoalV1(**data)


def _decode_signals(raw: object) -> GrowthSignalV1:
    data = dict(raw or {}) if isinstance(raw, dict) else {}
    data["top_channels"] = tuple(str(item) for item in data.get("top_channels") or ())
    data["notes"] = tuple(str(item) for item in data.get("notes") or ())
    return GrowthSignalV1(**data)


def _decode_hypothesis(raw: object) -> GrowthHypothesisV1:
    data = dict(raw or {}) if isinstance(raw, dict) else {}
    data["action_hints"] = dict(data.get("action_hints") or {})
    return GrowthHypothesisV1(**data)


def _decode_plan(payload: dict[str, Any]) -> StrategyPlanV1 | None:
    raw = payload.get("plan")
    if not isinstance(raw, dict):
        return None
    try:
        return StrategyPlanV1(
            schema_version=int(raw.get("schema_version") or 1),
            tenant_id=str(raw.get("tenant_id") or ""),
            created_ms=int(raw.get("created_ms") or 0),
            goal=_decode_goal(raw.get("goal")),
            signals=_decode_signals(raw.get("signals")),
            top_hypotheses=tuple(
                _decode_hypothesis(item)
                for item in list(raw.get("top_hypotheses") or ())
                if isinstance(item, dict)
            ),
            notes=tuple(str(item) for item in raw.get("notes") or ()),
        )
    except (TypeError, ValueError):
        return None


def load_plan_manifest(
    event_store: Any,
    *,
    tenant_id: str,
    business_id: str,
    decision_id: str,
) -> tuple[StrategyPlanV1, str] | None:
    log = EventLog(event_store, tenant=TenantScope(str(tenant_id)))
    business = str(business_id or "").strip()
    if not business:
        raise ValueError("BUSINESS_ID_REQUIRED")
    events = log.get_events(str(decision_id), GROWTH_STRATEGY_PLAN_MANIFEST)
    for event in reversed(events):
        if str((event.get("payload") or {}).get("business_id") or "").strip() != business:
            continue
        plan = _decode_plan(dict(event.get("payload") or {}))
        if plan is not None:
            return plan, str(event.get("event_id") or "")
    return None


def persist_plan_manifest(
    event_store: Any,
    *,
    tenant_id: str,
    business_id: str,
    user_id: str,
    decision_id: str,
    correlation_id: str,
    plan: StrategyPlanV1,
) -> str:
    existing = load_plan_manifest(
        event_store,
        tenant_id=str(tenant_id),
        business_id=str(business_id),
        decision_id=str(decision_id),
    )
    if existing is not None:
        existing_plan, event_id = existing
        if existing_plan != plan:
            raise RuntimeError("GROWTH_PLAN_MANIFEST_CONFLICT")
        return event_id

    event_id = _manifest_event_id(
        tenant_id=str(tenant_id),
        business_id=str(business_id),
        decision_id=str(decision_id),
    )
    log = EventLog(event_store, tenant=TenantScope(str(tenant_id)))
    try:
        log.emit(
            event_id=event_id,
            event_type=GROWTH_STRATEGY_PLAN_MANIFEST,
            source="growth_strategy",
            user_id=str(user_id),
            decision_id=str(decision_id),
            correlation_id=str(correlation_id),
            timestamp_ms=int(plan.created_ms),
            payload={
                "schema_version": 1,
                "business_id": str(business_id),
                "plan": asdict(plan),
            },
        )
    except Exception:
        raced = load_plan_manifest(
            event_store,
            tenant_id=str(tenant_id),
            business_id=str(business_id),
            decision_id=str(decision_id),
        )
        if raced is None or raced[0] != plan:
            raise
        return raced[1]
    return event_id


def sealed_growth_advisory(store, tenant, business, goal):
    from core.growth.strategy.backlog_store import load_generated_plan_for_decision
    key = owner_growth_review_key(goal)
    if not key:
        return None
    scope = dict(tenant_id=tenant, business_id=business, decision_id=f"api-command:{tenant}:{key}")
    manifest, completed = load_plan_manifest(store, **scope), load_generated_plan_for_decision(store, **scope)
    if (manifest and completed and len(manifest[0].top_hypotheses) == 1
            and json.dumps(asdict(manifest[0]), sort_keys=True) == json.dumps(asdict(completed[0]), sort_keys=True)
            and tuple(goal["constraints"]) == manifest[0].goal.constraints):
        return manifest, completed
    return None

def saved_growth_advisory(store, tenant, business, goal, hint):
    saved = sealed_growth_advisory(store, tenant, business, goal) if hint and goal["constraints"] == [hint.action_hints["review_key"]] else None
    if saved is not None:
        hints = saved[0][0].top_hypotheses[0].action_hints
        if {k:v for k,v in hints.items() if k != "window_end_ms"} == {k:v for k,v in hint.action_hints.items() if k != "window_end_ms"}:
            return saved
    return None

def mature_work_binding(store, tenant, business, actor, fingerprint, lead_id):
    if not isinstance(fingerprint, str):
        return None
    goal = {"mature_qualification_fingerprint":fingerprint,"constraints":["mature-qualification:"+fingerprint]}
    saved = sealed_growth_advisory(store, tenant, business, goal)
    if saved is None:
        return None
    manifest, completed = saved
    plan, hint = manifest[0], manifest[0].top_hypotheses[0]
    if (hint.metric != "canonical_mature_lead_qualification_30d" or "mature_qualification_evidence_only" not in plan.notes
            or hint.action_hints.get("mature_qualification_fingerprint") != fingerprint or lead_id not in hint.action_hints.get("review_lead_ids", [])
            or hint.action_hints.get("external_writes") is not False or hint.action_hints.get("budget_minor") != 0):
        return None
    decision, log = f"api-command:{tenant}:{owner_growth_review_key(goal)}", EventLog(store,tenant=tenant)
    if not all(any(e.get("event_id")==ref and e.get("user_id")==actor and e.get("source")=="growth_strategy" for e in log.get_events(decision,kind))
               for kind,ref in ((GROWTH_STRATEGY_PLAN_MANIFEST,manifest[1]),(GROWTH_STRATEGY_GENERATED,completed[1]))):
        return None
    return {"growth_review":fingerprint,"hypothesis_id":hint.hypothesis_id,"generation_event_id":completed[1],"plan_created_ms":plan.created_ms}


__all__ = ["load_plan_manifest", "persist_plan_manifest", "sealed_growth_advisory", "saved_growth_advisory", "mature_work_binding"]
