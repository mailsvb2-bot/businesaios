from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from adapters.api.fastapi.router_support import business_owner_scope, json_body
from entrypoints.api.owner_action_draft import OwnerActionDraftError, OwnerActionDraftProjector

CANON_BUSINESS_WORKSPACE_DECISION_ROUTES = True


def register_business_workspace_decision_routes(*, router: APIRouter, auth_bundle, projector: OwnerActionDraftProjector, event_store=None) -> None:
    @router.get('/business-workspace/learning-experiments', tags=['business-workspace'])
    def learning_experiments(request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope='provider_control_plane')
        from runtime.experiments.wiring import build_experiments_service

        if event_store is None:
            raise HTTPException(status_code=503, detail='learning_evidence_unavailable')
        service = build_experiments_service(event_store=event_store, tenant_id=tenant_id, business_id=business_id)
        return {"tenant_id": tenant_id, "business_id": business_id, "experiments": service.learning_catalog()}

    @router.get('/business-workspace/learning-review', tags=['business-workspace'])
    def learning_review(request: Request, policy_id: str, subject_id: str, experiment_id: str, metric_key: str, expected_evidence: str = "") -> dict:
        _, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope='provider_control_plane')
        from runtime.experiments.wiring import build_experiments_service
        from runtime.learning_loop import DefaultLearningLoopService

        store = event_store
        if expected_evidence and (len(expected_evidence) != 64 or any(c not in "0123456789abcdef" for c in expected_evidence)):
            raise HTTPException(status_code=422, detail="learning_evidence_fingerprint_invalid")
        if store is None:
            raise HTTPException(status_code=503, detail='learning_evidence_unavailable')
        if any(not value.strip() or len(value) > 200 for value in (policy_id, subject_id, experiment_id, metric_key)):
            raise HTTPException(status_code=422, detail='learning_scope_invalid')
        service = DefaultLearningLoopService(build_experiments_service(
            event_store=store, tenant_id=tenant_id, business_id=business_id,
        ))
        return {"tenant_id": tenant_id, "business_id": business_id, "experiment_id": experiment_id, "metric_key": metric_key, **service.run(policy_id=policy_id, subject_id=subject_id, experiment_id=experiment_id, metric_key=metric_key, expected_evidence=expected_evidence)}

    @router.post('/business-workspace/decision-draft', tags=['business-workspace'])
    async def decision_draft(request: Request) -> dict:
        _, tenant_id, business_id = business_owner_scope(request=request, auth_bundle=auth_bundle, required_scope='provider_control_plane')
        body = await json_body(request)
        try:
            return projector.project(
                tenant_id=tenant_id,
                business_id=business_id,
                run_id=str(body.get('run_id') or ''),
                decision_id=str(body.get('decision_id') or ''),
                action_id=str(body.get('action_id') or ''),
            )
        except OwnerActionDraftError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc


__all__ = ['CANON_BUSINESS_WORKSPACE_DECISION_ROUTES', 'register_business_workspace_decision_routes']
