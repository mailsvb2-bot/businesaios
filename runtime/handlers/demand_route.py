"""Executor adapter for the signed demand route."""
from __future__ import annotations

from typing import Any

CANON_DEMAND_ROUTE_HANDLER = True
CANON_THIN_HANDLER = True


def handle_route_lead(payload, effects, env) -> dict[str, Any]:
    body = dict(payload or {})
    result = {
        "decision_id": str(env.decision.decision_id),
        "correlation_id": str(env.decision.correlation_id),
        "route": body,
    }
    if body.get("requires_manual_review") is True:
        return {**result, "ok": True, "status": "manual_review"}
    if body.get("requires_manual_review") is not False:
        return {**result, "ok": False, "status": "blocked", "reason": "route_review_flag_invalid"}
    if body.get("delivery_channel") != "crm":
        return {**result, "ok": False, "status": "blocked", "reason": "route_transport_unconfigured"}
    tenant_id = body.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id.strip() or tenant_id == "demand_network":
        return {**result, "ok": False, "status": "blocked", "reason": "route_tenant_required"}
    delivery = effects.persist_routed_lead(
        decision_id=result["decision_id"], correlation_id=result["correlation_id"],
        tenant_id=tenant_id,
        business_id=str(body.get("selected_business_id") or ""),
        request_id=str(body.get("request_id") or ""),
        idempotency_key=str(body.get("idempotency_key") or ""),
    )
    return {**result, **delivery}


__all__ = ["CANON_DEMAND_ROUTE_HANDLER", "CANON_THIN_HANDLER", "handle_route_lead"]
