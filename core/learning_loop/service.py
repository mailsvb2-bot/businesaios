from __future__ import annotations

import re
from dataclasses import asdict
from math import isfinite
from typing import Protocol

from core.experiments.enums import ExperimentStatus, MetricDirection, RiskLevel, RolloutDecision
from core.experiments.errors import ExperimentsError
from core.experiments.service import ExperimentsService
from core.utils.canonical import payload_hash

from .builders.policy_update_proposal_builder import build_low_confidence_proposal
from .contracts import PolicyUpdateProposal
from .types import LearningBatch


class LearningLoopService(Protocol):
    def run(self, *, policy_id: str, subject_id: str, experiment_id: str = "", metric_key: str = "", expected_evidence: str = "") -> dict[str, object]: ...


class DefaultLearningLoopService:
    """Read-only advisory projection of canonical experiment evidence."""

    def __init__(self, experiments: ExperimentsService | None = None) -> None:
        self._experiments = experiments

    def run(self, *, policy_id: str, subject_id: str, experiment_id: str = "", metric_key: str = "", expected_evidence: str = "") -> dict[str, object]:
        base = {"policy_id": policy_id, "subject_id": subject_id, "advisory_only": True, "promotion_authorized": False}
        if not (experiment_id or metric_key or expected_evidence):
            return {**base, "status": "insufficient_evidence", "reason": "scoped_experiment_required",
                    "proposal": asdict(build_policy_update_proposal(LearningBatch(batch_id=f"{policy_id}:{subject_id}")))}
        if self._experiments is None or not all((policy_id, subject_id, experiment_id, metric_key)):
            return {**base, "status": "insufficient_evidence", "reason": "scoped_experiment_required"}
        try:
            plan, result, summary = self._experiments.learning_evidence(
                experiment_id=experiment_id, primary_metric_key=metric_key,
            )
        except ExperimentsError:
            return {**base, "status": "insufficient_evidence", "reason": "experiment_evidence_unavailable"}
        if plan.metadata.get("policy_id") != policy_id or plan.subject_key != subject_id:
            return {**base, "status": "insufficient_evidence", "reason": "experiment_policy_scope_mismatch"}
        metric = next(item for item in plan.metrics if item.metric_key == metric_key)
        valid = isfinite(summary.uplift) and isfinite(summary.p_value) and 0 <= summary.p_value <= 1
        if not valid:
            return {**base, "status": "insufficient_evidence", "reason": "invalid_experiment_statistics"}
        fingerprint = payload_hash({"plan": asdict(plan), "result": asdict(result)})
        if expected_evidence and expected_evidence != fingerprint:
            return {**base, "status": "stale_evidence", "reason": "experiment_evidence_changed"}
        versioned = bool(re.fullmatch(r"[^@\s]+@v[0-9A-Za-z._-]+", policy_id))
        sufficient = min(result.control.exposures, result.treatment.exposures) >= plan.minimum_sample_size > 0
        # The existing conversion evaluator only establishes positive uplift for increase metrics.
        favorable = (
            plan.status in {ExperimentStatus.EVALUATED, ExperimentStatus.COMPLETED}
            and versioned and sufficient and metric.direction == MetricDirection.INCREASE and not metric.guardrail
            and not any(item.guardrail for item in plan.metrics)
            and summary.uplift >= metric.minimum_detectable_effect
            and summary.rollout_decision == RolloutDecision.FULL
            and summary.significant and summary.uplift > 0 and summary.risk_level == RiskLevel.LOW
        )
        proposal = PolicyUpdateProposal(
            policy_name=policy_id, reason="experiment_supports_review" if favorable else "hold_for_review",
            confidence=0.0, evidence_result_id=result.result_id, evidence_fingerprint=fingerprint,
        )
        return {
            **base, "status": "review_candidate" if favorable else "hold",
            "experiment_id": experiment_id, "metric_key": metric_key, "result_id": result.result_id,
            "evidence_fingerprint": fingerprint, "policy_scope": "business_advisory", "versioned_policy": versioned,
            "deployment_block_reason": "platform_policy_requires_platform_governance",
            "control_exposures": result.control.exposures, "treatment_exposures": result.treatment.exposures,
            "uplift": summary.uplift, "p_value": summary.p_value, "significant": summary.significant,
            "risk_level": summary.risk_level.value, "rollout_decision": summary.rollout_decision.value,
            "reasons": list(summary.reasons), "proposal": asdict(proposal),
        }


def build_policy_update_proposal(batch: LearningBatch) -> PolicyUpdateProposal:
    return build_low_confidence_proposal(batch)


__all__ = [
    "DefaultLearningLoopService",
    "LearningLoopService",
    "build_policy_update_proposal",
]
