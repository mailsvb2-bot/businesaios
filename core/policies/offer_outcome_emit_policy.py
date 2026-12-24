from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kernel.world_state import WorldStateV1

AUTOMATION_POLICY_ID = "business_automation" + "@v1"
SCHEDULED_INTERNAL_ONLY = "internal_only"  # outcome of a scheduled run that recorded facts or found nothing to do


@dataclass
class OfferOutcomeEmitPolicyV1:
    """System policy: convert a prepared job into a tracking event.

    Invariants:
    - no side effects here; only produces a single action (track_event@v1)
    - deterministic for the same state.meta.job
    """
    id: str = "offer_outcome_emit" + "@v1"

    def propose(self, state: WorldStateV1):
        meta = getattr(state, "meta", None) or {}
        job: dict[str, Any] = {}
        if isinstance(meta, dict):
            j = meta.get("job")
            if isinstance(j, dict):
                job = dict(j)

        user_id = str(job.get("user_id") or "").strip() or "unknown"
        event_type = "offer_outcome"
        payload = dict(job)

        return type(
            "O",
            (),
            {"action": "track_event@v1", "payload": {"user_id": user_id, "event_type": event_type, "payload": payload}},
        )()


# Closed list of what a schedule may ask for: (action, op). Everything else stays an explicit owner command.
AUTOMATION_JOBS = frozenset({
    ("bookings@v1", "dispatch"), ("event_series@v1", "dispatch"), ("event_series@v1", "spend_guard"),
    ("event_series@v1", "spend_process"), ("sales_pipeline@v1", "followup_dispatch"), ("sales_pipeline@v1", "ai"),
})


@dataclass
class BusinessAutomationPolicyV1:
    """System policy: turn one due, read-only job of the automation loop into its ordinary owner action.

    The handler re-checks scope, consent, limits and idempotency exactly as for a typed command."""
    id: str = AUTOMATION_POLICY_ID

    def propose(self, state: WorldStateV1):
        meta = getattr(state, "meta", None)
        job = meta.get("job") if isinstance(meta, dict) else None
        job = job if isinstance(job, dict) else {}
        action, op = str(job.get("action") or ""), str(job.get("op") or "")
        tenant, actor = str(getattr(state, "tenant_id", "") or "").strip(), str(job.get("user_id") or "").strip()
        if (action, op) not in AUTOMATION_JOBS or not tenant or not actor:
            raise ValueError("automation_job_not_allowed")
        payload = {"tenant_id": tenant, "user_id": actor, "op": op, "arg": str(job.get("arg") or ""), "channel": "telegram"}
        if business := str(job.get("business_id") or "").strip():
            payload["business_id"] = business
        return type("O", (), {"action": action, "payload": payload})()
