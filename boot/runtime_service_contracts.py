from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from runtime.constructor_tokens import is_valid_runtime_construction_token
from runtime.sealed_types import SealedType

CANON_BOOT_RUNTIME_SERVICE_CONTRACTS = True
CANON_RUNTIME_DECISION_CORE_ALIAS_REMOVED = True
CANON_RUNTIME_DECISION_CORE_COMPAT_TRIPWIRE = True
CANON_RUNTIME_EXECUTION_SERVICE_ENVELOPE_ONLY = True


def _payload(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)

    decision = getattr(value, "decision", None)
    if decision is not None:
        payload = getattr(decision, "payload", None)
        if isinstance(payload, Mapping):
            body = dict(payload)
            body.setdefault(
                "action_type",
                str(getattr(decision, "action", "") or ""),
            )
            return body

    payload = getattr(value, "payload", None)
    if isinstance(payload, Mapping):
        body = dict(payload)
        body.setdefault(
            "action_type",
            str(getattr(value, "action_type", "") or ""),
        )
        return body
    return {}


def _max_allowed_risk(action: object) -> float:
    body = _payload(action)
    raw = body.get(
        "max_allowed_risk_score",
        body.get("risk_threshold", 0.80),
    )
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = 0.80
    return min(1.0, max(0.0, value))


def _validate_execution_envelope(envelope: object) -> None:
    decision = getattr(envelope, "decision", None)
    if decision is None:
        raise TypeError("canonical DecisionEnvelope required")
    if not str(getattr(decision, "decision_id", "") or "").strip():
        raise TypeError("DecisionEnvelope decision_id required")
    if not str(
        getattr(decision, "correlation_id", "") or ""
    ).strip():
        raise TypeError("DecisionEnvelope correlation_id required")
    if not str(getattr(decision, "action", "") or "").strip():
        raise TypeError("DecisionEnvelope action required")


@dataclass
class ActionExecutor(SealedType):
    _construction_token: object = field(repr=False)

    def __post_init__(self) -> None:
        if not is_valid_runtime_construction_token(self._construction_token):
            raise RuntimeError(
                "Illegal ActionExecutor construction. "
                "Use canonical boot factory path."
            )

    _binding: ContextVar = field(default_factory=lambda: ContextVar("runtime_action_owner_binding", default=None), init=False, repr=False)

    @contextmanager
    def _scope(self, runtime_executor, command_authority, dispatch):
        if self._binding.get() is not None:
            raise RuntimeError("runtime_action_owner_binding_invalid")
        token = self._binding.set((runtime_executor, command_authority, dispatch))
        try:
            yield
        finally:
            self._binding.reset(token)

    def bind_runtime(self, *, runtime_executor: Any, command_authority: Any):
        from runtime.execution.decision_execution_service import is_canonical_runtime_executor

        if not is_canonical_runtime_executor(runtime_executor) or not callable(command_authority):
            raise RuntimeError("runtime_action_owner_binding_invalid")
        return partial(self._scope, runtime_executor, command_authority, None)

    def bind_tenant_dispatch(self, dispatch: Any):
        if not callable(dispatch.execute):
            raise RuntimeError("runtime_action_owner_binding_invalid")
        return partial(self._scope, None, None, dispatch)

    def execute(self, action: object) -> dict:
        runtime_executor, command_authority, dispatch = self._binding.get() or (None, None, None)
        if dispatch is not None:
            return dispatch.execute(action)
        return execute_authenticated_runtime_action(action, executor=runtime_executor, authority=command_authority)


def execute_authenticated_runtime_action(action: object, *, executor: Any, authority: Any) -> dict:
    decision = getattr(action, "decision", None)
    details = {"decision_id": str(getattr(decision, "decision_id", "") or ""),
               "correlation_id": str(getattr(decision, "correlation_id", "") or "")}
    base = {"action_type": str(getattr(decision, "action", "") or type(action).__name__), "details": details}
    if executor is None:
        return {**base, "status": "blocked", "reason": "runtime_effect_executor_not_bound"}
    if str(decision.payload.get("tenant_id") or "") != str(executor._events.tenant_id):
        return {**base, "status": "blocked", "reason": "runtime_effect_executor_tenant_mismatch"}
    if not authority(decision):
        return {**base, "status": "blocked", "reason": "authenticated_action_operation_not_authorized"}
    from contracts import action_budget
    if action_budget.allowed_ad_funding_command(decision.action, decision.payload) and decision.payload["op"] in action_budget.AD_BUDGET_WRITE_OPS:
        from application.business_flows.automation_policy import current_budget_revision
        if not current_budget_revision(executor._runtime_infra.event_store, decision.payload):
            return {**base, "status": "blocked", "reason": "advertising_budget_revision_changed"}
    if action_budget.allowed_owner_booking_command(decision.action,decision.payload) or action_budget.allowed_owner_publication_command(decision.action,decision.payload):
        import time

        from application.business_flows import owner_booking_journey, publications
        booking=decision.action=="bookings@v1"
        change=owner_booking_journey.owner_web_booking_change if booking else publications.owner_web_change
        try: change(executor._runtime_infra.event_store,decision.payload,int(time.time()*1000))
        except (ValueError,KeyError,TypeError,RuntimeError,OSError): return {**base,"status":"blocked","reason":"booking_change_rejected" if booking else "publication_change_rejected"}
    result = executor.execute(action)
    output = result.output if isinstance(result.output, Mapping) else {}
    if result.decision_id != decision.decision_id or result.correlation_id != decision.correlation_id:
        return {**base, "status": "unverified", "reason": "runtime_result_identity_mismatch"}
    if not result.ok:
        return {**base, "status": "blocked", "reason": result.error or "runtime_execution_blocked"}
    verification = output.get("verification") or {}
    delivery = output.get("effect_delivery") or {}
    reconciliation = delivery.get("reconciliation") or {}
    if not (verification.get("verified") is True
            and delivery.get("runtime_outbox_status") == "delivered"
            and reconciliation.get("is_clean") is True
            and (reconciliation.get("recovery_plan") or {}).get("recovery_action") == "noop"):
        return {**base, "status": "unverified", "reason": "runtime_execution_evidence_incomplete"}
    if decision.payload.get("op") == "crm_note" and action_budget.crm_owner_work_coordinates(decision.action, decision.payload) is not None:
        # The full internal verifier metadata includes the signed note text; only the owner CRM read path may expose it.
        summary = {k: verification[k] for k in ("verified", "status", "code", "decision_fingerprint", "matched_evidence_ids") if k in verification}
        return {**base, "status":"verified", "details":{**details, "verification":summary, "effect_delivery":{"runtime_outbox_status":delivery["runtime_outbox_status"],"reconciliation":{"is_clean":reconciliation["is_clean"],"recovery_plan":{"recovery_action":reconciliation["recovery_plan"]["recovery_action"]}}}, "lead":output.get("lead")}}
    if action_budget.sales_ai_source_coordinates(decision.action, decision.payload) is not None:
        return {**base, "status":"verified", "details":{**details,"verification":verification,"effect_delivery":delivery,"sales_ai_receipt":output.get("sales_ai_receipt"),"customer_message_sent":output.get("customer_message_sent")}}
    if action_budget.allowed_ad_funding_command(decision.action, decision.payload):
        return {**base, "status": "verified", "details": {**details, "verification": verification, "effect_delivery": delivery, **{k: output[k] for k in ("budget_result", "balance", "financial_write_authorized", "provider_payment_initiated", "credited") if k in output}}}
    return {**base, "status": "verified", "details": {**details, "verification": verification,
            "effect_delivery": delivery, **({"experiment_id": output.get("experiment_id"), "experiment_status": output.get("experiment_status"), "plan_fingerprint": output.get("plan_fingerprint")} if decision.action in action_budget.EXPERIMENT_DRAFT_ACTIONS else {"publication_result":output.get("publication_result")} if action_budget.allowed_owner_publication_command(decision.action,decision.payload) else {"cost_statement_id": output.get("cost_statement_id"), "financial_write_authorized": output.get("financial_write_authorized")} if action_budget.allowed_owner_cost_command(decision.action,decision.payload) else {"completion": output.get("completion")} if decision.action == "business_admin@v1" else {"lead": output.get("lead")} if decision.action == "sales_pipeline@v1" else {"booking_result":output.get("booking_result")} if decision.action=="bookings@v1" else {"setting": output.get("setting")})}}


@dataclass
class RuntimeDecisionExecutionService(SealedType):
    """Runtime-owned governed execution for issued envelopes only.

    This service cannot issue, optimize, price, select, or transform a
    recommendation. It receives one canonical DecisionEnvelope, evaluates it
    through the governance chain, and delegates execution to the action owner.
    """

    governance_chain: object
    action_executor: object
    _construction_token: object = field(repr=False)

    def __post_init__(self) -> None:
        if not is_valid_runtime_construction_token(self._construction_token):
            raise RuntimeError(
                "Illegal runtime decision execution service construction. "
                "Use canonical boot factory path."
            )

    def execute(self, envelope: object) -> dict:
        _validate_execution_envelope(envelope)
        allowed = self.governance_chain.evaluate(envelope)
        decision = envelope.decision
        if not allowed:
            return {
                "status": "blocked",
                "reason": "governance_rejected",
                "decision_id": str(decision.decision_id),
                "action": str(decision.action),
            }
        return self.action_executor.execute(envelope)

    def execute_action(self, envelope: object) -> dict:
        """Historical execution name with envelope-only semantics."""

        return self.execute(envelope)


class RuntimeDecisionCore(SealedType):
    """Compatibility tripwire, not an alias and not an executable service.

    Historical imports of ``RuntimeDecisionCore`` must fail closed instead of
    silently resolving to ``RuntimeDecisionExecutionService``. The only
    sovereign decision issuer remains ``core.ai.decision_core.DecisionCore``.
    """

    CANON_RUNTIME_DECISION_CORE_COMPAT_TRIPWIRE = True

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError(
            "RuntimeDecisionCore compatibility alias is removed. "
            "Use core.ai.decision_core.DecisionCore for sovereign issuance or "
            "RuntimeDecisionExecutionService for governed runtime execution."
        )


@dataclass
class GovernanceChain(SealedType):
    risk_engine: object
    reward_guard: object
    simulation_gate: object
    kill_switch: object
    action_budget: object
    _construction_token: object = field(repr=False)

    def __post_init__(self) -> None:
        if not is_valid_runtime_construction_token(self._construction_token):
            raise RuntimeError(
                "Illegal GovernanceChain construction. "
                "Use canonical boot factory path."
            )

    def evaluate(self, action: object) -> bool:
        if not self.kill_switch.allow():
            return False
        if not self.reward_guard.validate(action):
            return False
        if not self.simulation_gate.allow(action):
            return False
        if not self.action_budget.allow(action):
            return False
        return not self.risk_engine.score(action) > _max_allowed_risk(action)


__all__ = [
    "ActionExecutor",
    "CANON_BOOT_RUNTIME_SERVICE_CONTRACTS",
    "CANON_RUNTIME_DECISION_CORE_ALIAS_REMOVED",
    "CANON_RUNTIME_DECISION_CORE_COMPAT_TRIPWIRE",
    "CANON_RUNTIME_EXECUTION_SERVICE_ENVELOPE_ONLY",
    "GovernanceChain",
    "RuntimeDecisionCore",
    "RuntimeDecisionExecutionService",
]
