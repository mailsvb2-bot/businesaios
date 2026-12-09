from __future__ import annotations

from core.experiments.guards.experiment_state_guard import ExperimentStateGuard
from core.experiments.guards.metric_membership_guard import MetricMembershipGuard
from core.experiments.guards.result_consistency_guard import ResultConsistencyGuard
from config.strategic_growth_policy import DEFAULT_EXPERIMENTS_SERVICE_POLICY, ExperimentsServicePolicy
from core.experiments.enums import RiskLevel, RolloutDecision
from core.experiments.types import EvaluationSummary, Experiment, ExperimentResult, VariantMetricSnapshot


def build_evaluation_summary(*, plan, result, unsafe_rollout_guard) -> EvaluationSummary:
    ExperimentStateGuard().ensure_reportable(plan)
    MetricMembershipGuard().ensure_defined(plan, result.primary_metric_key)
    ResultConsistencyGuard().ensure_matches_plan(plan, result)
    unsafe_rollout_guard.ensure_safe(
        decision=result.rollout_decision,
        risk_level=result.risk_level,
        significant=result.significant,
    )
    return EvaluationSummary(
        experiment_id=result.experiment_id,
        significant=result.significant,
        uplift=result.uplift,
        p_value=result.p_value,
        risk_level=result.risk_level,
        rollout_decision=result.rollout_decision,
        reasons=list(result.notes),
    )


def build_variant_metric_snapshot(*, variant_id: str, exposures: int, conversions: int, value: float) -> VariantMetricSnapshot:
    return VariantMetricSnapshot(
        variant_id=variant_id,
        exposures=exposures,
        conversions=conversions,
        value=value,
    )


# backward-compatible legacy function surface

def build_empty_result(
    experiment: Experiment,
    *,
    policy: ExperimentsServicePolicy | None = None,
) -> ExperimentResult:
    service_policy = policy or DEFAULT_EXPERIMENTS_SERVICE_POLICY
    snapshot = VariantMetricSnapshot(variant_id="legacy", exposures=0, conversions=0, value=service_policy.legacy_snapshot_value)
    return ExperimentResult(
        result_id="res_legacy_empty",
        experiment_id=experiment.experiment_id,
        primary_metric_key="legacy_metric",
        control_variant_id="legacy_control",
        treatment_variant_id="legacy_treatment",
        control=snapshot,
        treatment=snapshot,
        uplift=service_policy.legacy_uplift,
        p_value=service_policy.legacy_p_value,
        significant=False,
        risk_level=RiskLevel.MEDIUM,
        rollout_decision=RolloutDecision.HOLD,
        notes=["legacy empty result"],
    )
