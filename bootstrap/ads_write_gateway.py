from __future__ import annotations

from dataclasses import dataclass
from inspect import isawaitable
from typing import Any

from interfaces.ads.base import AdsConnector
from interfaces.ads.registry import AdsConnectorRegistry
from runtime.ads import BudgetGuardrails, CircuitBreaker, EventLogSink
from runtime.observability.error_handling import swallow

CANON_BOOT_ADS_WRITE_GATEWAY_FINAL_OWNER = True
CANON_BOOT_WIRING_ONLY = True

Json = dict[str, Any]


@dataclass(frozen=True)
class AdsWriteRequest:
    tenant_id: str
    platform: str
    plan: Json
    correlation_key: str = ""


class AdsWriteGateway:
    """Guarded writes facade over Ads connectors.

    Lives in runtime/boot to keep layer direction strict:
      core -> (no provider imports)
      runtime -> wiring + guarded IO
      platform_layer/interfaces -> connectors
    """

    def __init__(
        self,
        *,
        registry: AdsConnectorRegistry,
        guardrails: BudgetGuardrails,
        circuit_breaker: CircuitBreaker,
        sink: EventLogSink,
        writes_enabled: bool,
    ) -> None:
        self._registry = registry
        self._guard = guardrails
        self._cb = circuit_breaker
        self._sink = sink
        self._writes_enabled = bool(writes_enabled)

    @property
    def writes_enabled(self) -> bool:
        return self._writes_enabled

    async def apply_plan(self, req: AdsWriteRequest, *, connector: AdsConnector | None = None) -> Json:
        if not self._writes_enabled:
            return {"status": "skipped", "reason": "writes_disabled"}

        if not self._cb.allow(key=f"ads:{req.tenant_id}:{req.platform}"):
            return {"status": "skipped", "reason": "circuit_breaker"}

        if not self._guard.allow_apply(platform=req.platform, plan=req.plan):
            return {"status": "skipped", "reason": "guardrails"}

        platform = getattr(getattr(connector, "platform", None), "value", getattr(connector, "platform", None))
        if connector is not None and platform != req.platform:
            return {"status": "skipped", "reason": "bound_connector_platform_mismatch", "platform": req.platform}
        c: AdsConnector | None = connector or self._registry.get_optional(req.platform)
        if c is None:
            return {"status": "skipped", "reason": "connector_not_configured", "platform": req.platform}

        # Contract alignment:
        # Interfaces AdsConnector exposes async write primitive: create_or_update(...)
        # Gateway applies a "plan" by executing a sequence of create_or_update operations.
        if not isinstance(req.plan, dict):
            return {"status": "blocked", "reason": "invalid_plan", "applied": 0, "results": []}
        ops = req.plan.get("ops")
        if not ops:
            return {"status": "skipped", "reason": "empty_plan"}
        if not isinstance(ops, list | tuple) or not all(
            isinstance(op, dict) and isinstance(op.get("account_id"), str)
            and op["account_id"].strip() and isinstance(op.get("object_type"), str)
            and op["object_type"].strip() and isinstance(op.get("payload"), dict)
            for op in ops
        ):
            return {"status": "blocked", "reason": "invalid_plan_operation", "applied": 0, "results": []}

        # No durable per-operation reservation in this legacy batch gateway.
        # Do not partially execute a batch that might be replayed as a whole.
        if len(ops) != 1:
            return {"status": "blocked", "reason": "batch_reservation_required", "applied": 0, "results": []}
        results = []
        for op in ops:
            try:
                account_id = str(op.get("account_id") or "").strip()
                object_type = str(op.get("object_type") or "").strip()
                payload = dict(op.get("payload") or {})
                if not account_id or not object_type:
                    results.append({"status": "skipped", "reason": "invalid_op", "op": op})
                    continue
                results.append(
                    await c.create_or_update(
                        tenant_id=req.tenant_id,
                        account_id=account_id,
                        object_type=object_type,
                        payload=payload,
                    )
                )
            except Exception:
                swallow(__name__, "ads_write_gateway.apply_plan")
                results.append({"status": "error", "reason": "connector_error"})

        # A missing/unknown provider status cannot count as execution. This is
        # acceptance only; reviewed publication still requires provider readback.
        accepted_statuses = {"ok", "accepted", "verified", "created", "updated", "applied", "success", "executed"}
        accepted = sum(
            isinstance(row, dict) and isinstance(row.get("status"), str)
            and row["status"] in accepted_statuses and row.get("ok") is not False
            and bool(str(row.get("object_id") or "").strip())
            for row in results
        )
        # Provider readback is owned by submit_reviewed_ad_publication, not here.
        out: Json = {"status": "ok" if accepted == len(ops) else "blocked",
                     "accepted": accepted, "applied": 0, "verified": 0, "results": results}
        try:
            self._sink.emit(
                tenant_id=req.tenant_id,
                user_id=None,
                event_type="ads_plan_acceptance_observed",
                payload={
                    "platform": req.platform,
                    "correlation_key": req.correlation_key,
                    "plan": req.plan,
                    "result": out,
                },
            )
        except Exception:
            swallow(__name__, "ads_write_gateway.emit")
        return out

@dataclass(frozen=True)
class ReviewedAdPublication:
    """A single media-bearing write request, not a permission grant."""

    tenant_id: str
    business_id: str
    publication_job_id: str
    platform: str
    account_id: str
    object_type: str
    payload: Json
    asset: Any
    approval_reference: str
    execution_reference: str


async def submit_reviewed_ad_publication(
    *, gateway: AdsWriteGateway, request: ReviewedAdPublication,
    verify_approval: Any, reserve_execution: Any, verify_provider: Any,
    connection_readiness: Any = None, connector: AdsConnector | None = None,
) -> Json:
    """Canonical guarded one-shot publish with authoritative provider read-back.

    All three injected authorities must come from server-owned durable owners.
    Missing proof fails closed. An ambiguous provider result must be reconciled
    under the original reservation, never retried with a new write.
    """
    from contracts.ad_publication_asset import require_scoped_asset_review
    from interfaces.ads.registry import CONNECTORS

    def blocked(reason: str) -> Json:
        return {"status": "blocked", "reason": reason,
                "publication_job_id": request.publication_job_id}

    if not request.tenant_id or not request.business_id or not request.publication_job_id:
        return blocked("scope_missing")
    if not request.account_id or not request.approval_reference or not request.execution_reference:
        return blocked("publication_binding_missing")
    if request.platform not in CONNECTORS:
        return blocked("unknown_ads_provider")
    provider = CONNECTORS[request.platform]
    if not (provider["implemented"] and provider["write"] and provider["verify"]):
        return blocked("provider_write_and_verification_unavailable")
    if not provider["production_ready"]:
        from runtime.ads.connector_wiring import per_connection_readiness_enabled

        if not per_connection_readiness_enabled() or not callable(connection_readiness) or connector is None:
            return blocked("provider_write_and_verification_unavailable")
        try:
            ready = connection_readiness(
                tenant_id=request.tenant_id, business_id=request.business_id,
                platform=request.platform, account_id=request.account_id,
            )
            if isawaitable(ready):
                ready = await ready
        except Exception:
            return blocked("connection_readiness_unverified")
        scope = (request.tenant_id, request.business_id, request.account_id)
        if (not isinstance(ready, dict) or ready.get("ready") is not True or
                tuple((ready.get("scope") or {}).get(key) for key in
                      ("tenant_id", "business_id", "account_id")) != scope):
            return blocked("connection_not_ready")
    try:
        require_scoped_asset_review(
            request.asset, tenant_id=request.tenant_id,
            business_id=request.business_id,
            publication_job_id=request.publication_job_id,
        )
    except (TypeError, ValueError, PermissionError, RuntimeError):
        return blocked("asset_not_eligible")
    if not all(callable(x) for x in (verify_approval, reserve_execution, verify_provider)):
        return blocked("canonical_authorities_missing")
    proof = verify_approval(
        tenant_id=request.tenant_id, business_id=request.business_id,
        publication_job_id=request.publication_job_id,
        approval_reference=request.approval_reference,
        payload=request.payload, asset=request.asset,
    )
    if proof is not True:
        return blocked("owner_approval_not_verified")
    reservation = reserve_execution(
        tenant_id=request.tenant_id, business_id=request.business_id,
        publication_job_id=request.publication_job_id,
        execution_reference=request.execution_reference,
    )
    if reservation != "claimed":
        return blocked("publication_execution_already_reserved")
    # A subsequent exception or network ambiguity preserves the durable
    # reservation, preventing duplicate advertisements and spending.
    provider_object_id = None
    try:
        action = AdsWriteRequest(
            tenant_id=request.tenant_id, platform=request.platform,
            correlation_key=request.execution_reference,
            plan={"ops": [{"account_id": request.account_id, "object_type": request.object_type,
                            "payload": request.payload}]},
        )
        result = await (gateway.apply_plan(action, connector=connector) if connector is not None
                        else gateway.apply_plan(action))
        if result.get("status") != "ok" or len(result.get("results") or ()) != 1:
            return blocked("canonical_ads_gateway_declined")
        receipt = result["results"][0]
        if not isinstance(receipt, dict) or not receipt.get("object_id"):
            return blocked("provider_acceptance_ambiguous")
        provider_object_id = receipt["object_id"]
        evidence = verify_provider(
            tenant_id=request.tenant_id, business_id=request.business_id,
            platform=request.platform, account_id=request.account_id,
            publication_job_id=request.publication_job_id,
            object_id=receipt["object_id"],
            asset=request.asset,
        )
        if isawaitable(evidence):
            evidence = await evidence
        if not isinstance(evidence, dict) or evidence.get("verified") is not True:
            # the ad exists under this reservation; later read-back (not a new write) settles it
            return {**blocked("provider_publication_unconfirmed"), "provider_object_id": receipt["object_id"],
                    "provider_status": str((evidence or {}).get("status") or "unknown") if isinstance(evidence, dict) else "unknown"}
        if evidence.get("object_id") != receipt["object_id"]:
            return {**blocked("provider_identity_mismatch"), "provider_object_id": provider_object_id}
        try:
            gateway._sink.emit(
                tenant_id=request.tenant_id,
                user_id=None,
                event_type="ads_publication_verified",
                payload={
                    "business_id": request.business_id,
                    "publication_job_id": request.publication_job_id,
                    "platform": request.platform,
                    "account_id": request.account_id,
                    "object_type": request.object_type,
                    "provider_object_id": receipt["object_id"],
                    "execution_reference": request.execution_reference,
                    "verification": {key: value for key, value in evidence.items() if key != "raw"},
                },
            )
        except Exception:
            return {**blocked("verification_evidence_persistence_failed"),
                    "provider_object_id": receipt["object_id"]}
        return {
            "status": "verified", "publication_job_id": request.publication_job_id,
            "provider_object_id": receipt["object_id"],
            "execution_reference": request.execution_reference,
        }
    except Exception:
        result = blocked("publication_outcome_ambiguous")
        if provider_object_id is not None:
            result["provider_object_id"] = provider_object_id
        return result
