"""Single account-review command owner; no account merger or permission writer."""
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
