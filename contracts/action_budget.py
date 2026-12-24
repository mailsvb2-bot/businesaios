from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ActionBudget:
    currency: str = ''
    amount: float = 0.0
    daily_cap: float = 0.0


# Closed read-only routes exempted from action-budget consumption.
ADMIN_ANALYTICS_ROUTES = frozenset({
    "admin:segments", "admin:ab", "admin:giftshare", "admin:funnel2", "admin:kpi",
})

EXPERIMENT_DRAFT_FIELDS = frozenset({"tenant_id", "business_id", "actor_id", "action_id", "meta", "idempotency_key",
    "draft_only", "name", "hypothesis", "primary_metric", "minimum_sample_size", "duration_days", "overlap_keys"})

# These fields are allowed only as the complete, server-validated qualification proposal.
QUALIFICATION_DRAFT_FIELDS = frozenset({"experiment_id", "subject_key", "audience_key", "variants", "metadata"})


def qualification_draft_requested(payload):
    return bool(QUALIFICATION_DRAFT_FIELDS & set(payload))


def qualification_draft_shape(payload):
    metadata = payload.get("metadata")
    fingerprint = metadata.get("historical_cohort_fingerprint", "") if isinstance(metadata, dict) else ""
    audience = payload.get("audience_key")
    return (set(payload) >= QUALIFICATION_DRAFT_FIELDS and isinstance(fingerprint, str)
            and len(fingerprint) == 64 and all(char in "0123456789abcdef" for char in fingerprint)
            and set(metadata) == {"historical_cohort_fingerprint", "sample_basis"}
            and metadata["sample_basis"] == "operational_floor_not_power_calculation"
            and payload.get("experiment_id") == "exp_" + fingerprint[:32]
            and payload.get("subject_key") == "lead" and isinstance(audience, str) and bool(audience)
            and payload.get("overlap_keys") == ["lead_qualification:" + audience]
            and payload.get("primary_metric") == "canonical_lead_verified_capture_30d"
            and payload.get("duration_days") == 60 and payload.get("minimum_sample_size") == 100
            and payload.get("variants") == [{"name": "Текущий сценарий", "role": "control", "traffic_share": 0.5},
                {"name": "Уточнение потребности", "role": "treatment", "traffic_share": 0.5}])


def allowed_experiment_draft(payload):
    if not qualification_draft_requested(payload):
        return not set(payload) - EXPERIMENT_DRAFT_FIELDS
    return not set(payload) - EXPERIMENT_DRAFT_FIELDS - QUALIFICATION_DRAFT_FIELDS and qualification_draft_shape(payload)
