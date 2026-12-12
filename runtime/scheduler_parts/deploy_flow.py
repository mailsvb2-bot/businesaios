from __future__ import annotations
from ml.policy_rollout_manager import RolloutGuardViolation
from runtime.observability.error_handling import swallow
from runtime.scheduler_helpers import build_system_world_state, cleanup_rollout
from runtime.scheduler_parts.decision_request import request_scheduler_decision_execution
from runtime.scheduler_parts.result import LearningJobResult
CANON_RUNTIME_SCHEDULER_DEPLOY_FLOW_GATEWAY_ONLY = True
CANON_RUNTIME_SCHEDULER_DEPLOY_FLOW_NO_RAW_DECISION_ISSUE = True
def apply_auto_deploy_guard(*, auto_deploy_guard, best_policy_id: str, rollout_pct: int, skip_result) -> int | LearningJobResult:
    if type(rollout_pct) is not int or not 0 <= rollout_pct <= 100:
        return skip_result("autodeploy_guard:invalid_rollout_pct")
    pct = rollout_pct
    if auto_deploy_guard is None:
        return pct
    verdict = auto_deploy_guard.allow(
        proposal={"kind": "deploy", "candidate_policy_id": best_policy_id, "rollout_pct": pct}
    )
    if not verdict.ok:
        return skip_result(f"autodeploy_guard:{verdict.reason}")
    allowed_pct = verdict.rollout_pct
    if type(allowed_pct) is not int or not 0 <= allowed_pct <= pct:
        return skip_result("autodeploy_guard:invalid_rollout_pct")
    return allowed_pct
def begin_rollout(*, policy_rollout_manager, baseline_state, best_policy_id: str, rollout_pct: int, now_ms: int, rollout_id: str) -> None:
    policy_rollout_manager.start_rollout(
        rollout_id=rollout_id,
        baseline_policy_id=str(baseline_state.active_policy_id),
        candidate_policy_id=best_policy_id,
        traffic_fraction=max(0.01, min(1.0, float(rollout_pct) / 100.0)),
        now_ms=now_ms,
    )
def request_rollout_execution(
    *,
    decision_core,
    executor,
    policy_rollout_manager,
    rollout,
    auto_deploy_guard,
    best_policy_id: str,
    rollout_pct: int,
    now_ms: int,
    rollout_id: str,
    on_cleanup_error_module: str,
    decision_input_provider=None,
):
    status_fn = getattr(decision_core, "shadow_rollout_status", None)
    status = status_fn(best_policy_id) if callable(status_fn) else None
    if status is None:
        return LearningJobResult(status="skip", reason="shadow_authority_unavailable")
    if not isinstance(status, dict) or type(status.get("registered")) is not bool or type(status.get("promotable")) is not bool or (status["promotable"] and not status["registered"]):
        return LearningJobResult(status="skip", reason="shadow_authority_invalid")
    effective_pct = int(rollout_pct) if status["promotable"] else 0
    if int(rollout_pct) > 0 and status.get("registered") and not status.get("promotable"):
        return LearningJobResult(status="shadow_evidence_pending", reason="shadow_evidence_pending")
    if effective_pct > 0:
        try:
            begin_rollout(policy_rollout_manager=policy_rollout_manager, baseline_state=rollout.state(), best_policy_id=best_policy_id, rollout_pct=effective_pct, now_ms=now_ms, rollout_id=rollout_id)
        except RolloutGuardViolation as exc:
            return LearningJobResult(status="skip", reason=f"rollout_guard:{exc.__class__.__name__}")
    try:
        ws = build_system_world_state(
            now_ms=now_ms,
            safe_mode=False,
            proposal={"kind": "deploy", "candidate_policy_id": best_policy_id, "rollout_pct": effective_pct},
        )
        res = request_scheduler_decision_execution(
            issuer=decision_core,
            executor=executor,
            world_state=ws,
            proposal={"kind": "deploy", "candidate_policy_id": best_policy_id, "rollout_pct": effective_pct},
            generated_at_ms=int(now_ms),
            safe_mode=False,
            decision_input_provider=decision_input_provider,
        )
    except Exception:
        if effective_pct > 0:
            cleanup_rollout(policy_rollout_manager, rollout_id)
        raise
    if not res.ok:
        if effective_pct > 0:
            cleanup_rollout(policy_rollout_manager, rollout_id)
        return LearningJobResult(status="deploy_failed", reason="executor_failed")
    if effective_pct > 0:
        rollout.begin_rollout(best_policy_id, effective_pct)
    if auto_deploy_guard is not None:
        try:
            auto_deploy_guard.note_deploy_executed()
        except Exception:
            swallow(on_cleanup_error_module, "runtime/scheduler.py")
    return LearningJobResult(status="shadow_registered" if effective_pct == 0 else "deploy_requested", decision_id=res.decision_id)
