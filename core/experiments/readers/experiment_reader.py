from __future__ import annotations

from core.experiments.errors import ExperimentNotFoundError
from core.experiments.types import ExperimentPlan


class ExperimentReader:
    def __init__(self, repository) -> None:
        self._repository = repository

    def get(self, experiment_id: str) -> ExperimentPlan:
        plan = self._repository.get(experiment_id)
        if plan is None:
            raise ExperimentNotFoundError(f"experiment not found: {experiment_id}")
        return plan

    def learning_catalog(self) -> list[dict]:
        return [
            {"experiment_id": plan.experiment_id, "name": plan.name, "policy_id": plan.metadata["policy_id"],
             "subject_id": plan.subject_key, "metrics": [metric.metric_key for metric in plan.metrics]}
            for plan in self._repository.list_all() if plan.metadata.get("policy_id")
        ]
