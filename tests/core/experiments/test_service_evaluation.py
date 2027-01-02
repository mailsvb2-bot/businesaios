import pytest

from core.experiments.builders.experiment_plan_builder import ExperimentPlanBuilder
from core.experiments.enums import MetricDirection, RiskLevel, RolloutDecision, VariantRole
from core.experiments.errors import MetricNotDefinedError
from core.experiments.repositories.assignment_repository import InMemoryAssignmentRepository
from core.experiments.repositories.experiment_repository import InMemoryExperimentRepository
from core.experiments.repositories.result_repository import InMemoryResultRepository
from core.experiments.service import ExperimentsService


def _service():
    return ExperimentsService(
        experiment_repository=InMemoryExperimentRepository(),
        assignment_repository=InMemoryAssignmentRepository(),
        result_repository=InMemoryResultRepository(),
    )


def _draft_plan():
    builder = ExperimentPlanBuilder()
    return builder.build(
        name="Homepage CTA",
        hypothesis="New CTA improves conversion",
        subject_key="user",
        audience_key="all",
        owner="growth",
        variant_definitions=[
            ("control", VariantRole.CONTROL, 0.5),
            ("treatment", VariantRole.TREATMENT, 0.5),
        ],
        metric_definitions=[
            ("conversion_rate", MetricDirection.INCREASE, 0.01, False),
        ],
        minimum_sample_size=100,
        overlap_keys=["homepage"],
    )


def test_evaluate_from_snapshots_persists_prepared_result():
    service = _service()
    plan = service.register_experiment(_draft_plan())
    summary = service.evaluate_from_snapshots(
        experiment_id=plan.experiment_id,
        primary_metric_key="conversion_rate",
        control_exposures=200,
        control_conversions=20,
        treatment_exposures=200,
        treatment_conversions=35,
    )
    read_back = service.evaluate(experiment_id=plan.experiment_id, primary_metric_key="conversion_rate")
    assert read_back.experiment_id == summary.experiment_id
    assert read_back.uplift == summary.uplift


def test_evaluate_rejects_unknown_metric():
    service = _service()
    plan = service.register_experiment(_draft_plan())
    with pytest.raises(MetricNotDefinedError):
        service.evaluate_from_snapshots(
            experiment_id=plan.experiment_id,
            primary_metric_key="revenue_per_user",
            control_exposures=200,
            control_conversions=20,
            treatment_exposures=200,
            treatment_conversions=35,
        )


def test_learning_review_reads_persisted_experiment_without_promotion():
    from dataclasses import replace

    from core.learning_loop.contracts import PolicyUpdateProposal
    from core.learning_loop.policy import is_promotion_allowed
    from core.learning_loop.service import DefaultLearningLoopService

    service = _service()
    plan = service.register_experiment(replace(_draft_plan(), metadata={"policy_id": "policy@v1"}))
    review = DefaultLearningLoopService(service)
    args = {"policy_id": "policy@v1", "subject_id": "user", "experiment_id": plan.experiment_id,
            "metric_key": "conversion_rate"}
    assert review.run(**args)["status"] == "insufficient_evidence"
    service.evaluate_from_snapshots(
        experiment_id=plan.experiment_id, primary_metric_key="conversion_rate",
        control_exposures=2000, control_conversions=200,
        treatment_exposures=2000, treatment_conversions=600,
    )
    result = review.run(**args)
    assert result["status"] == "review_candidate"
    assert result["result_id"] and result["uplift"] > 0
    assert (result["control_conversions"], result["control_exposures"]) == (200, 2000)
    assert (result["treatment_conversions"], result["treatment_exposures"]) == (600, 2000)
    assert result["promotion_authorized"] is False
    assert review.run(**{**args, "policy_id": "foreign"})["status"] == "insufficient_evidence"

    fingerprint = result["evidence_fingerprint"]
    assert review.run(**args, expected_evidence=fingerprint)["evidence_fingerprint"] == fingerprint
    assert review.run(**args, expected_evidence="0" * 64)["status"] == "stale_evidence"

    assert not is_promotion_allowed(PolicyUpdateProposal("policy@v1", "review", 1.0, result["result_id"], fingerprint))


def test_learning_review_preserves_zero_control_and_observed_conversions():
    from dataclasses import replace

    from core.learning_loop.service import DefaultLearningLoopService

    service = _service()
    plan = service.register_experiment(replace(_draft_plan(), metadata={"policy_id": "policy@v1"}))
    service.evaluate_from_snapshots(experiment_id=plan.experiment_id, primary_metric_key="conversion_rate",
                                    control_exposures=2000, control_conversions=0,
                                    treatment_exposures=2000, treatment_conversions=300)
    review = DefaultLearningLoopService(service)
    args = dict(policy_id="policy@v1", subject_id="user", experiment_id=plan.experiment_id, metric_key="conversion_rate")
    result = review.run(**args)
    assert result["control_conversions"] == 0 and result["treatment_conversions"] == 300
    assert result["control_exposures"] == result["treatment_exposures"] == 2000
    assert result["uplift"] == .15  # Canonical evaluator fallback, not relative uplift.
    assert result["promotion_authorized"] is False
    assert review.run(**args, expected_evidence=result["evidence_fingerprint"]) == result
    stale = review.run(**args, expected_evidence="0" * 64)
    assert "control_conversions" not in stale and "treatment_conversions" not in stale


def test_learning_evidence_is_the_single_evaluation_read_path(monkeypatch):
    from core.experiments.types import EvaluationSummary

    service = _service()
    summary = EvaluationSummary("exp", False, 0.0, 1.0, RiskLevel.MEDIUM, RolloutDecision.HOLD)
    captured = []

    def read(**kwargs):
        captured.append(kwargs)
        return None, None, summary

    monkeypatch.setattr(service, "learning_evidence", read)
    assert service.evaluate("exp", "conversion_rate") is summary
    assert captured == [{"experiment_id": "exp", "primary_metric_key": "conversion_rate"}]
