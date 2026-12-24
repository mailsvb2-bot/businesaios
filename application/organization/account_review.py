"""Single account-review command owner. It records consent and the merge plan; permissions are changed by the executor."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def review_account_consolidation(store, *, tenant_id: str, business_id: str, actor_id: str,
                                 action: str, body: Mapping[str, Any]) -> dict[str, Any]:
    import time

    from core.admin.roles_read_model import account_consolidation_preview, account_review_records
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW
    from core.events.log import EventLog

    now = int(time.time() * 1000)
    if store is None:
        raise ValueError("account_review_unavailable")
    scope = {"tenant_id": tenant_id, "business_id": business_id}
    review_id = str(body.get("review_id") or "")
    if len(review_id) != 32 or any(ch not in "0123456789abcdef" for ch in review_id):
        raise KeyError("account_review_not_found")
    if action == "request":
        plan = account_consolidation_preview(store, **scope, source_user_id=body.get("source_user_id"),
                                                  target_user_id=body.get("target_user_id"))
        if body.get("preview_fingerprint") != plan["preview_fingerprint"]:
            raise ValueError("account_review_stale")
        keys = ("source_user_id", "target_user_id", "preview_fingerprint")
        try:
            existing = account_review_records(store, **scope, review_id=review_id, now_ms=now)
        except KeyError:
            existing = None
        if existing is not None:
            if existing["requested_by"] != actor_id or not existing["review_valid"] or any(existing[key] != plan[key] for key in keys):
                raise ValueError("account_review_conflict")
            return existing
        payload = {key: plan[key] for key in keys}
        payload.update(step="requested", expires_at_ms=now + 900_000)
    else:
        plan = account_review_records(store, **scope, review_id=review_id, now_ms=now,
                                      participant_id=None if action == "status" else actor_id)
        if action in ("status", "participant_status"):
            return plan
        if action == "withdraw" and actor_id in plan["withdrawn_account_ids"]:
            return plan  # lost acknowledgement of a terminal withdrawal
        if action not in ("confirm", "withdraw") or not plan["review_valid"] or body.get("preview_fingerprint") != plan["preview_fingerprint"]:
            raise ValueError("account_review_stale")
        if action == "confirm" and actor_id in plan["confirmed_account_ids"]:
            return plan
        payload = {"step": "confirmed" if action == "confirm" else "withdrawn", "preview_fingerprint": plan["preview_fingerprint"]}
    EventLog(store, tenant=tenant_id).emit(event_type=ACCOUNT_CONSOLIDATION_REVIEW,
        source="account_consolidation_review", user_id=actor_id,
        payload={**payload, "business_id": business_id, "review_id": review_id}, timestamp_ms=now)
    return account_review_records(store, **scope, review_id=review_id, now_ms=now)


def begin_account_merge(store, *, tenant_id: str, business_id: str, operator_id: str, review_id: str, fingerprint: str,
                        reason: str) -> dict[str, Any]:
    """Plan fixed at the operator's approval. A repeated call returns the same plan, so an interrupted merge is finished, not redone."""
    import time

    from core.admin.roles_read_model import account_merge_record, account_review_records, platform_admin
    from core.events.event_types import ACCOUNT_CONSOLIDATION_REVIEW
    from core.events.log import EventLog

    if not platform_admin(operator_id):
        raise ValueError("account_merge_operator_required")
    started = account_merge_record(store, tenant_id=tenant_id, review_id=review_id)
    if started:
        if started["preview_fingerprint"] != fingerprint:
            raise ValueError("account_review_stale")
        return started
    now = int(time.time() * 1000)
    plan = account_review_records(store, tenant_id=tenant_id, business_id=business_id, review_id=review_id, now_ms=now)
    if not plan["review_valid"] or plan["preview_fingerprint"] != fingerprint:
        raise ValueError("account_review_stale")
    if not plan["both_accounts_confirmed"]:
        raise ValueError("account_merge_needs_both_confirmations")
    if "nonlocal_access_requires_platform_review" in plan["blockers"]:
        raise ValueError("account_merge_nonlocal_access")
    if not 3 <= len(reason) <= 500:
        raise ValueError("account_merge_reason_required")
    payload = {"step": "merge_started", "business_id": business_id, "review_id": review_id, "preview_fingerprint": fingerprint, "reason": reason,
               **{key: plan[key] for key in ("source_user_id", "target_user_id", "source_roles")}}
    EventLog(store, tenant=tenant_id).emit(event_type=ACCOUNT_CONSOLIDATION_REVIEW, source="account_consolidation_review",
                                           user_id=operator_id, payload=payload, timestamp_ms=now)
    return {**payload, "merged": False}
