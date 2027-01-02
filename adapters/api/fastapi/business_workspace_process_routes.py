from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from adapters.api.fastapi.router_support import business_owner_scope, json_body, owner_idempotency_key
from application.process_discovery import (
    CanonicalProcessWorkspace,
    ProcessRequestIdempotency,
    ProcessRequestIdempotencyError,
    ProcessWorkspaceError,
)
from entrypoints.api.headless_models import ExecuteGoalRequest
from entrypoints.api.request_context import RequestContext

CANON_BUSINESS_WORKSPACE_PROCESS_ROUTES = True


def _raise_workspace_error(exc: ProcessWorkspaceError | ProcessRequestIdempotencyError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc


def _begin(
    *, idempotency: ProcessRequestIdempotency, tenant_id: str, operation: str, raw_key: str, semantic_scope: Mapping[str, Any]
):
    try:
        return idempotency.begin(
            tenant_id=tenant_id, operation=operation, raw_key=raw_key, semantic_scope=semantic_scope,
        )
    except ProcessRequestIdempotencyError as exc:
        _raise_workspace_error(exc)


def _mark_failed(idempotency: ProcessRequestIdempotency, lease, reason: object) -> None:
    try:
        idempotency.fail(lease=lease, reason=str(reason or "process_request_failed"))
    except Exception:
        return


def _finish_mutation(idempotency, lease, operation, *, mark_unexpected=False):
    if lease.replay_payload is not None:
        return lease.replay_payload
    try:
        result = operation()
    except ProcessWorkspaceError as exc:
        _mark_failed(idempotency, lease, exc.code)
        _raise_workspace_error(exc)
    except Exception as exc:
        if mark_unexpected:
            _mark_failed(idempotency, lease, exc.__class__.__name__)
        raise
    idempotency.complete(lease=lease, payload=result)
    return result


def register_business_workspace_process_routes(
    *,
    router: APIRouter,
    auth_bundle,
    workspace: CanonicalProcessWorkspace,
    headless_handlers,
    request_idempotency: ProcessRequestIdempotency,
    enforce_public_security: Callable[..., RequestContext],
) -> None:
    @router.post("/business-workspace/process-observations", tags=["business-workspace"])
    async def record_process_observation(request: Request) -> dict:
        principal, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        body = await json_body(request)
        raw_key = owner_idempotency_key(request)
        lease = _begin(
            idempotency=request_idempotency, tenant_id=tenant_id, operation="record_observation", raw_key=raw_key,
            semantic_scope={"business_id": business_id, "payload": body},
        )
        user_id = str(getattr(principal, "subject_id", None) or getattr(principal, "user_id", None) or "owner")
        return _finish_mutation(request_idempotency, lease, lambda: workspace.record_observation(
            tenant_id=tenant_id, business_id=business_id, user_id=user_id, payload=body, request_id=raw_key,
        ))

    @router.get("/business-workspace/process-observations/suggestions", tags=["business-workspace"])
    async def process_observation_suggestions(request: Request) -> dict:
        from config.env_flags import env_bool

        _, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        if not env_bool("BAI_PROCESS_AUTO_OBSERVATIONS_ENABLED", False):  # P2-40, default OFF
            raise HTTPException(status_code=404, detail="process_observation_suggestions_disabled")
        return workspace.suggest_observations(tenant_id=tenant_id, business_id=business_id)

    @router.get("/business-workspace/process-opportunities", tags=["business-workspace"])
    async def process_opportunities(request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        try:
            return workspace.discover(tenant_id=tenant_id, business_id=business_id)
        except ProcessWorkspaceError as exc:
            _raise_workspace_error(exc)

    @router.post(
        "/business-workspace/process-opportunities/{opportunity_id}/blueprint",
        tags=["business-workspace"],
    )
    async def build_process_blueprint(opportunity_id: str, request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        body = await json_body(request)
        clean_opportunity_id = str(opportunity_id or "").strip()
        lease = _begin(
            idempotency=request_idempotency, tenant_id=tenant_id, operation="build_blueprint",
            raw_key=owner_idempotency_key(request),
            semantic_scope={"business_id": business_id, "opportunity_id": clean_opportunity_id, "payload": body},
        )
        return _finish_mutation(request_idempotency, lease, lambda: workspace.build(
            tenant_id=tenant_id, business_id=business_id, opportunity_id=clean_opportunity_id, payload=body,
        ))

    @router.post(
        "/business-workspace/process-blueprints/{blueprint_id}/decision",
        tags=["business-workspace"],
    )
    async def run_process_blueprint_decision(blueprint_id: str, request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        clean_blueprint_id = str(blueprint_id or "").strip()
        try:
            advisory = workspace.decision_request(
                tenant_id=tenant_id, business_id=business_id, blueprint_id=clean_blueprint_id,
            )
        except ProcessWorkspaceError as exc:
            _raise_workspace_error(exc)
        goal_request = ExecuteGoalRequest(
            goal=str(advisory["objective"]),
            business_id=business_id,
            tenant_id=tenant_id,
            max_steps=1,
            meta={
                "source": "owner_workspace",
                "process_blueprint_id": str(advisory["blueprint_id"]),
                "process_baseline_fingerprint": str(advisory["baseline_fingerprint"]),
                "server_bound_process_blueprint": True,
            },
        )
        enforce_public_security(
            route_path="/goals/execute",
            request_context=RequestContext.from_http_request(request, metadata={"route": "/goals/execute"}),
            body=goal_request.model_dump(),
            http_request=request,
        )
        lease = _begin(
            idempotency=request_idempotency, tenant_id=tenant_id, operation="run_blueprint_decision",
            raw_key=owner_idempotency_key(request),
            semantic_scope={"business_id": business_id, "blueprint_id": clean_blueprint_id},
        )
        def execute():
            result = headless_handlers.execute_goal(goal_request)
            result_payload = {**(result.model_dump() if hasattr(result, "model_dump") else dict(result)), "process_blueprint_id": clean_blueprint_id, "process_baseline_fingerprint": str(advisory["baseline_fingerprint"])}
            workspace.bind_decision_result(
                tenant_id=tenant_id, business_id=business_id, blueprint_id=clean_blueprint_id, result=result_payload,
            )
            return result_payload

        return _finish_mutation(request_idempotency, lease, execute, mark_unexpected=True)

    @router.get(
        "/business-workspace/process-blueprints/{blueprint_id}/measurement",
        tags=["business-workspace"],
    )
    async def measure_process_blueprint(blueprint_id: str, request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(
            request=request, auth_bundle=auth_bundle, required_scope="provider_control_plane"
        )
        try:
            return workspace.measure(
                tenant_id=tenant_id, business_id=business_id, blueprint_id=str(blueprint_id or "").strip(),
            )
        except ProcessWorkspaceError as exc:
            _raise_workspace_error(exc)


__all__ = ["CANON_BUSINESS_WORKSPACE_PROCESS_ROUTES", "register_business_workspace_process_routes"]
