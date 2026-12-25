from __future__ import annotations

import json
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

EXPERIMENT_DRAFT_ACTIONS = frozenset({"create_experiment@v1", "discard_experiment_draft@v1"})
_DRAFT_SCOPE_FIELDS = frozenset({"tenant_id", "business_id", "actor_id", "action_id", "meta", "idempotency_key"})
EXPERIMENT_DRAFT_FIELDS = _DRAFT_SCOPE_FIELDS | {"draft_only", "name", "hypothesis", "primary_metric", "minimum_sample_size", "duration_days", "overlap_keys"}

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

def program_completion_coordinates(action, payload):
    if (action != "business_admin@v1" or payload.get("op") != "program_lesson_complete" or payload.get("channel") != "web"
            or set(payload) - _DRAFT_SCOPE_FIELDS - {"op", "channel", "user_id", "arg"}):
        return None
    try:
        raw = payload["arg"]
        if not isinstance(raw, str) or len(raw) > 1024:
            return None
        data = json.loads(raw)
        if (set(data) == {"program_id", "enrollment_id", "lesson_position"}
                and all(isinstance(data[k], str) and 0 < len(data[k]) <= 200 and data[k] == data[k].strip() for k in ("program_id", "enrollment_id"))
                and type(data["lesson_position"]) is int and 1 <= data["lesson_position"] <= 100):
            return data
    except (ValueError, KeyError, TypeError):
        pass
    return None


def allowed_market_growth_command(action, payload):
    meta, goal = payload.get("meta") or {}, payload.get("goal")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    return (isinstance(proof, dict) and action == "growth_strategy_generate@v1" and payload.get("channel") == "web"
            and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "goal"}
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or []) and isinstance(goal, dict) and set(goal) == {"market_evidence_id", "constraints"}
            and isinstance(goal.get("market_evidence_id"), str) and bool(goal["market_evidence_id"]) and isinstance(goal["constraints"], list)
            and len(goal["constraints"]) == 1 and isinstance(goal["constraints"][0], str) and goal["constraints"][0].startswith("market:"))



AD_FUNDING_READBACK_OPS = frozenset({"ad_balance", "ad_funding_check", "ad_funding_handoff", "ad_funding_assess"})
AD_BUDGET_WRITE_OPS = frozenset({"ad_budget_set", "ad_budget_hold", "ad_budget_release", "ad_budget_sync"})


def allowed_ad_funding_command(action, payload):
    meta = payload.get("meta")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    arg, op = payload.get("arg"), payload.get("op")
    return (isinstance(proof, dict) and action == "business_admin@v1" and payload.get("channel") == "web"
            and op in AD_FUNDING_READBACK_OPS | AD_BUDGET_WRITE_OPS and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "op", "arg"}
            and isinstance(arg, str) and 0 < len(arg) <= (160 if op in {"ad_balance", "ad_funding_check"} else 4096)
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or []))

def crm_next_coordinates(action, payload):
    """Authenticated owner-local scheduling command only; no messaging or other CRM mutation."""
    meta, arg = payload.get("meta"), payload.get("arg")
    proof = meta.get("authenticated_command") if isinstance(meta, dict) else None
    if not (isinstance(proof, dict) and action == "sales_pipeline@v1" and payload.get("op") == "crm_next"
            and payload.get("channel") == "web" and not set(payload) - _DRAFT_SCOPE_FIELDS - {"user_id", "channel", "op", "arg"}
            and isinstance(arg, str) and 0 < len(arg) <= 1024
            and payload.get("actor_id") == payload.get("user_id") == meta.get("actor_id") == proof.get("subject") and bool(payload.get("user_id"))
            and payload.get("business_id") == proof.get("business_id") and proof.get("source") == "authenticated_api"
            and "owner" in (meta.get("role_ids") or [])):
        return None
    try:
        row = json.loads(arg)
        if (isinstance(row, dict) and set(row) == {"lead_id", "next_contact_at_ms"}
                and isinstance(row["lead_id"], str) and 0 < len(row["lead_id"]) <= 200 and row["lead_id"] == row["lead_id"].strip()
                and (row["next_contact_at_ms"] is None or type(row["next_contact_at_ms"]) is int and 0 < row["next_contact_at_ms"] <= 253402300799999)):
            return row
    except (ValueError, KeyError, TypeError):
        pass
    return None

def allowed_experiment_command(action, payload):
    if action == "create_experiment@v1":
        return payload.get("draft_only") is True and allowed_experiment_draft(payload)
    fingerprint, experiment_id = payload.get("expected_plan_fingerprint"), payload.get("experiment_id")
    return (action == "discard_experiment_draft@v1" and not set(payload) - _DRAFT_SCOPE_FIELDS - {"experiment_id", "expected_plan_fingerprint", "confirmed_discard"}
            and payload.get("confirmed_discard") is True and isinstance(experiment_id, str) and experiment_id.startswith("exp_")
            and len(experiment_id) == 36 and isinstance(fingerprint, str) and len(fingerprint) == 64
            and all(c in "0123456789abcdef" for c in experiment_id[4:] + fingerprint))
