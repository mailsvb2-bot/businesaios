"""Canonical post-decision execution contract owner.

This module centralizes the only allowed post-decision path:
    decision -> guard -> execution -> verification -> state update -> evidence -> next-step context

It owns no decision logic and no effect dispatching. External effects require
independently attributed evidence before outcome persistence. Hermetic no-op
transports are treated separately because they prove that no external actuation
occurred and therefore cannot create an external-evidence obligation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from application.evidence.evidence_verifier import EvidenceVerifier
from runtime.boot.actions_registry import get_spec
from runtime.execution.dispatcher import offline_effect_noop
from runtime.execution.evidence_trust import (
    external_confirmation_required,
    extract_trusted_router_evidence,
    result_has_trusted_external_evidence,
    sanitize_feedback_payload,
)
from runtime.execution.outcome_persistence_lock import persist_verified_outcome
from shared.types import mapping_or_empty as _safe_dict

CANON_RUNTIME_EXECUTION_CONTRACT_LOCK_OWNER = True
CANON_RUNTIME_EXECUTION_CONTRACT_NO_DECISION_LOGIC = True
CANON_RUNTIME_EXECUTION_CONTRACT_NO_SELF_ISSUED_EVIDENCE = True
CANON_RUNTIME_EXECUTION_CONTRACT_REGISTRY_BOUND_VERIFICATION = True
CANON_RUNTIME_EXECUTION_RECEIPT_EXTERNAL_CONFIRMATION_SPLIT = True

_NON_ACTUATION_OUTCOMES = frozenset({"dry_run", "blocked", "duplicate", "skipped", "failed"})


class ExecutionContractLockError(RuntimeError):
    """Raised when post-dispatch verification cannot authorize persistence."""


@dataclass(frozen=True, slots=True)
class VerificationStageResult:
    verified: bool
    verification: dict[str, Any]
    evidence_bundle: dict[str, Any]
    next_step_context: dict[str, Any]




def _checkpoint(*, executor: Any, env: Any, stage: str, payload: Mapping[str, Any] | None = None) -> None:
    reliability = getattr(executor, "_reliability", None)
    if reliability is None:
        return
    reliability.append_checkpoint(
        env,
        stage=stage,
        checkpoint_id=f"{stage}:{getattr(getattr(env, 'decision', None), 'decision_id', 'unknown')}",
        payload=dict(payload or {}),
    )


def _decision_observed_at(env: Any) -> str:
    decision = getattr(env, "decision", None)
    raw = getattr(decision, "issued_at_ms", None)
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=UTC).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return "1970-01-01T00:00:00+00:00"


def _extract_feedback_payload(output: Mapping[str, Any]) -> dict[str, Any]:
    for key in ("feedback", "verification_feedback", "effect_feedback"):
        value = output.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    return {}


def _conditional_confirmation_mode(
    *,
    action_name: str,
    payload: Mapping[str, Any],
    output: Mapping[str, Any],
) -> str:
    if action_name == "suggest_offer_patch@v1":
        return "required" if str(payload.get("notify_user_id") or "").strip() else "not_required"

    if action_name == "apply_offer_patch@v1":
        mode = str(payload.get("mode") or "dry_run").strip().casefold()
        if mode == "dry_run":
            return "not_required"
        if mode not in {"apply", "rollback"}:
            return "required"
        outcome = str(output.get("status") or "").strip().casefold()
        return "not_required" if outcome in _NON_ACTUATION_OUTCOMES else "required"

    if bool(payload.get("dry_run", True)):
        return "not_required"
    outcome = str(output.get("ads_apply_status") or output.get("status") or "").strip().casefold()
    return "not_required" if outcome in _NON_ACTUATION_OUTCOMES else "required"


def _action_verification_contract(
    action_name: str,
    payload: Mapping[str, Any],
    output: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    try:
        spec = get_spec(action_name)
    except KeyError:
        return "external_effect", "required"

    category = str(spec.execution_category)
    canonical_mode = str(spec.external_confirmation_mode)
    normalized_output = _safe_dict(output)

    # A hermetic transport no-op means no external mutation occurred. Its local
    # receipt is sufficient to prove the deterministic no-op outcome and must
    # not be confused with provider confirmation for a real external effect.
    if offline_effect_noop(normalized_output):
        return category, "not_required"

    requested_mode = str(
        payload.get("external_confirmation_mode")
        or payload.get("confirmation_mode")
        or ""
    ).strip().casefold()
    if canonical_mode == "required" or requested_mode == "required":
        return category, "required"
    if canonical_mode == "conditional":
        return category, _conditional_confirmation_mode(
            action_name=str(action_name),
            payload=payload,
            output=normalized_output,
        )
    return category, "not_required"


def _build_action_payload(*, env: Any, output: Mapping[str, Any] | None = None) -> dict[str, Any]:
    decision = getattr(env, "decision", None)
    payload = _safe_dict(getattr(decision, "payload", {}) or {})
    action_name = str(getattr(decision, "action", "") or "")
    decision_id = str(getattr(decision, "decision_id", "") or "")
    category, confirmation_mode = _action_verification_contract(action_name, payload, output)
    return {
        **payload,
        "action_type": action_name,
        "action_id": str(payload.get("action_id") or decision_id),
        "decision_id": decision_id,
        "correlation_id": str(getattr(decision, "correlation_id", "") or ""),
        "external_confirmation_mode": confirmation_mode,
        "action_category": category,
        "requested_at": _decision_observed_at(env),
    }


def _build_execution_receipt(*, env: Any, output: Mapping[str, Any]) -> dict[str, Any]:
    decision = getattr(env, "decision", None)
    payload = _safe_dict(getattr(decision, "payload", {}) or {})
    return {
        "ok": True,
        "executed": True,
        "status": str(output.get("status") or "executed"),
        "source": "executor",
        "decision_id": str(getattr(decision, "decision_id", "") or ""),
        "correlation_id": str(getattr(decision, "correlation_id", "") or ""),
        "action": str(getattr(decision, "action", "") or ""),
        "action_id": str(
            output.get("action_id")
            or payload.get("action_id")
            or getattr(decision, "decision_id", "")
            or ""
        ),
        "observed_at": _decision_observed_at(env),
        "payload": dict(output),
    }


def _enforce_external_evidence_trust(
    *,
    action: Mapping[str, Any],
    result: Mapping[str, Any],
    verification: Mapping[str, Any],
    verified: bool,
) -> tuple[dict[str, Any], bool]:
    normalized = dict(verification)
    if not verified or not external_confirmation_required(action):
        return normalized, verified
    if result_has_trusted_external_evidence(result):
        return normalized, verified

    normalized.update(
        {
            "verified": False,
            "status": "untrusted_evidence",
            "code": "untrusted_external_evidence",
            "message": "external effect lacks explicitly attributed trusted evidence",
            "source_of_truth": "none",
            "retryable": False,
        }
    )
    return normalized, False


def verify_execution_contract(
    *,
    executor: Any,
    env: Any,
    output: Mapping[str, Any] | None,
) -> VerificationStageResult:
    normalized_output = _safe_dict(output)
    verifier = getattr(executor, "_evidence_verifier", None) or EvidenceVerifier()
    action = _build_action_payload(env=env, output=normalized_output)
    if env.decision.action == "business_admin@v1" and getattr(env.decision, "policy_id", "") == "authenticated-api-command@v1" and action.get("op") == "program_lesson_complete":
        from application.decisioning.authenticated_command import verify_program_completion

        if not verify_program_completion(getattr(getattr(executor, "_runtime_infra", None), "event_store", None), action.get("tenant_id"), action.get("business_id"), action.get("actor_id"), env.decision.payload, normalized_output):
            raise ExecutionContractLockError("program_completion_readback_mismatch")
        action.update(action_category="internal_bookkeeping", external_confirmation_mode="not_required")
    from contracts import action_budget

    if action_budget.allowed_owner_cost_command(env.decision.action,env.decision.payload) and normalized_output.get("ok") is True:
        from application.decisioning.authenticated_command import verify_owner_cost_statement
        if not verify_owner_cost_statement(getattr(getattr(executor,"_runtime_infra",None),"event_store",None),action.get("tenant_id"),action.get("business_id"),action.get("actor_id"),env.decision.payload,{**normalized_output,"decision_id":str(env.decision.decision_id)}, binding_reader=getattr(executor,"_read_historical_order_cost_binding",None)): raise ExecutionContractLockError("cost_statement_readback_mismatch")
        action.update(action_category="internal_bookkeeping",external_confirmation_mode="not_required")
    if action_budget.allowed_ad_funding_command(env.decision.action, env.decision.payload) and action.get("op") in action_budget.AD_BUDGET_WRITE_OPS and normalized_output.get("ok") is True:
        from application.business_flows.automation_policy import verify_budget_change
        from application.organization.projector import durable_experiment_owner

        store = getattr(getattr(executor, "_runtime_infra", None), "event_store", None)
        tenant, business, actor = action.get("tenant_id"), action.get("business_id"), action.get("actor_id")
        if not durable_experiment_owner(store, tenant, business, actor) or not verify_budget_change(store, tenant, business, action["op"], env.decision.payload["arg"], normalized_output["budget_result"]):
            raise ExecutionContractLockError("advertising_budget_readback_mismatch")
        action.update(action_category="internal_bookkeeping", external_confirmation_mode="not_required")
    if (action_budget.crm_owner_work_coordinates(env.decision.action, env.decision.payload) is not None or action_budget.sales_ai_source_coordinates(env.decision.action, env.decision.payload) is not None) and normalized_output.get("ok") is True:
        from application.decisioning.authenticated_command import verify_crm_next
        if not verify_crm_next(getattr(getattr(executor, "_runtime_infra", None), "event_store", None),
                action.get("tenant_id"), action.get("business_id"), action.get("actor_id"), env.decision.payload, {**normalized_output, "decision_id":str(env.decision.decision_id)}):
            raise ExecutionContractLockError("crm_next_readback_mismatch")
        action.update(action_category="internal_bookkeeping", external_confirmation_mode="not_required")
    if action_budget.allowed_owner_booking_command(env.decision.action,env.decision.payload) or action_budget.allowed_owner_publication_command(env.decision.action,env.decision.payload):
        from application.business_flows import owner_booking_journey, publications
        booking=env.decision.action=="bookings@v1"
        verify=owner_booking_journey.verify_owner_booking if booking else publications.verify_owner_publication
        if not verify(getattr(getattr(executor,"_runtime_infra",None),"event_store",None),action.get("tenant_id"),action.get("business_id"),action.get("actor_id"),env.decision.payload,normalized_output,decision=env.decision.decision_id,correlation=env.decision.correlation_id): raise ExecutionContractLockError("booking_readback_mismatch" if booking else "publication_readback_mismatch")
        action.update(action_category="internal_bookkeeping",external_confirmation_mode="not_required")
    hermetic_noop = offline_effect_noop(normalized_output)
    router_evidence = {} if hermetic_noop else extract_trusted_router_evidence(normalized_output)
    feedback = sanitize_feedback_payload(_extract_feedback_payload(normalized_output))

    result = verifier.verify(
        action=action,
        execution_receipt=_build_execution_receipt(env=env, output=normalized_output),
        feedback=feedback,
        router_evidence=router_evidence or None,
        now=datetime.fromisoformat(_decision_observed_at(env)),
    ).to_dict()
    verification = _safe_dict(result.get("verification"))
    verified = bool(result.get("verified"))
    verification, verified = _enforce_external_evidence_trust(
        action=action,
        result=result,
        verification=verification,
        verified=verified,
    )

    external_verified = verified and not hermetic_noop and result_has_trusted_external_evidence(result)
    verification["external_outcome_verified"] = external_verified
    evidence_bundle = _safe_dict(result.get("evidence_bundle"))
    outcome = _safe_dict(verification.get("outcome") or {})
    external_refs = list(verification.get("external_refs") or outcome.get("external_refs") or [])
    next_step_context = {
        "decision_id": str(getattr(getattr(env, "decision", None), "decision_id", "") or ""),
        "correlation_id": str(getattr(getattr(env, "decision", None), "correlation_id", "") or ""),
        "verified": verified,
        "execution_verified": verified,
        "external_outcome_verified": external_verified,
        "verification_status": str(verification.get("status") or ("verified" if verified else "failed")),
        "external_refs": external_refs,
    }
    _checkpoint(
        executor=executor,
        env=env,
        stage="verification",
        payload={
            "verified": verified,
            "execution_verified": verified,
            "external_outcome_verified": external_verified,
            "status": next_step_context["verification_status"],
            "code": str(verification.get("code") or ""),
        },
    )
    if not verified:
        raise ExecutionContractLockError(
            str(verification.get("code") or verification.get("status") or "verification_failed")
        )
    return VerificationStageResult(
        verified=True,
        verification=verification,
        evidence_bundle=evidence_bundle,
        next_step_context=next_step_context,
    )


def commit_verified_execution(
    *,
    executor: Any,
    env: Any,
    output: Mapping[str, Any] | None,
    verification_result: VerificationStageResult,
) -> dict[str, Any]:
    if not verification_result.verified:
        raise ExecutionContractLockError("unverified_commit_forbidden")
    normalized_output = _safe_dict(output)
    persistence = persist_verified_outcome(
        executor=executor,
        env=env,
        verification={
            **dict(verification_result.verification),
            "verified": True,
            "execution_verified": True,
        },
    )
    return {
        **normalized_output,
        "verification": dict(verification_result.verification),
        "evidence_bundle": dict(verification_result.evidence_bundle),
        "next_step_context": dict(verification_result.next_step_context),
        "persistence": dict(persistence),
    }


__all__ = [
    "CANON_RUNTIME_EXECUTION_CONTRACT_LOCK_OWNER",
    "CANON_RUNTIME_EXECUTION_CONTRACT_NO_DECISION_LOGIC",
    "CANON_RUNTIME_EXECUTION_CONTRACT_NO_SELF_ISSUED_EVIDENCE",
    "CANON_RUNTIME_EXECUTION_CONTRACT_REGISTRY_BOUND_VERIFICATION",
    "CANON_RUNTIME_EXECUTION_RECEIPT_EXTERNAL_CONFIRMATION_SPLIT",
    "ExecutionContractLockError",
    "VerificationStageResult",
    "commit_verified_execution",
    "verify_execution_contract",
]
