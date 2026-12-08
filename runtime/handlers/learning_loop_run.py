from __future__ import annotations

from dataclasses import dataclass

from runtime.learning_loop import LearningLoopService

CANON_THIN_HANDLER = True

@dataclass(slots=True)
class LearningLoopRunHandler:
    service: LearningLoopService

    def handle(self, *, policy_id: str, subject_id: str, experiment_id: str = "", metric_key: str = "", expected_evidence: str = "") -> dict[str, object]:
        if not (experiment_id or metric_key or expected_evidence):
            return self.service.run(policy_id=policy_id, subject_id=subject_id)
        return self.service.run(policy_id=policy_id, subject_id=subject_id, experiment_id=experiment_id, metric_key=metric_key, expected_evidence=expected_evidence)
