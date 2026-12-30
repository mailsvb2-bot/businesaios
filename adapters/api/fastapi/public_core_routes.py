from __future__ import annotations

from pathlib import Path

from anyio import CapacityLimiter, to_thread
from fastapi import HTTPException, Request, Response

from entrypoints.api.action_models import ExecuteActionRequest, ExecuteActionResponse
from entrypoints.api.baseline_models import (
    PromoteBaselineRequest,
    PromoteBaselineResponse,
    SelectBaselineRequest,
    SelectBaselineResponse,
)
from entrypoints.api.business_memory_models import (
    BusinessMemoryGetRequest,
    BusinessMemoryPatternsResponse,
    BusinessMemoryRecentRunsRequest,
    BusinessMemoryRecentRunsResponse,
    BusinessMemoryResponse,
    BusinessMemorySummaryRequest,
    BusinessMemorySummaryResponse,
)
from entrypoints.api.drift_models import (
    DriftAuditRequest,
    DriftAuditResponse,
    RollbackBaselineRequest,
    RollbackBaselineResponse,
)
from entrypoints.api.governance_advanced_models import (
    BusinessMemoryGovernanceSummaryRequest,
    BusinessMemoryGovernanceSummaryResponse,
    DriftTrendRequest,
    DriftTrendResponse,
    JoinedHistoryRequest,
    JoinedHistoryResponse,
    PromoteScenarioBaselineRequest,
    PromoteScenarioBaselineResponse,
    PromotionEvidenceVerifyRequest,
    PromotionEvidenceVerifyResponse,
    RollbackRecommendationRequest,
    RollbackRecommendationResponse,
    RollbackTimelineRequest,
    RollbackTimelineResponse,
)
from entrypoints.api.headless_models import ExecuteGoalRequest, ExecuteGoalResponse
from entrypoints.api.health_models import HealthResponse
from entrypoints.api.owner_action_provenance import bind_verified_owner_action_provenance
from entrypoints.api.request_context import RequestContext

FRONTEND_RELEASE_MANIFEST = Path(__file__).resolve().parents[3] / 'frontend' / 'dist' / 'release-manifest.json'

def register_public_core_routes(*, router, health_handler, handlers, headless_handlers, governance_handlers, business_memory_handlers, governance_advanced_handlers, enforce_public_security, owner_action_draft_projector=None, auth_bundle=None, owner_event_store=None, qualification_draft_guard=None, direct_resolver=None, crm_replay_guard=None) -> None:
    @router.get('/release-manifest.json', tags=['system'])
    def release_manifest() -> Response:
        if not FRONTEND_RELEASE_MANIFEST.is_file():
            raise HTTPException(503, 'release_manifest_unavailable')
        return Response(FRONTEND_RELEASE_MANIFEST.read_bytes(), media_type='application/json', headers={'Cache-Control': 'no-store'})

    @router.get('/health', response_model=HealthResponse, tags=['system'])
    @router.get('/healthz', response_model=HealthResponse, tags=['system'])
    def health() -> HealthResponse:
        return health_handler.health()

    @router.get('/readyz', response_model=HealthResponse, tags=['system'])
    def readiness() -> HealthResponse:
        return health_handler.readiness()

    @router.get('/storagez', response_model=HealthResponse, tags=['system'])
    def storage_readiness() -> HealthResponse:
        return health_handler.storage()

    @router.get('/executionz', response_model=HealthResponse, tags=['system'])
    def execution_readiness() -> HealthResponse:
        return health_handler.execution()

    # The canonical action path uses synchronous verification and an isolated
    # authenticated worker process. Keep a single execution slot per API
    # instance, as before, but do not occupy the ASGI event loop while waiting.
    # The full owner decision and final readback execute in the same slot.
    action_execution_slot = CapacityLimiter(1)

    @router.post('/actions/execute', response_model=ExecuteActionResponse)
    async def execute_action(http_request: Request, request: ExecuteActionRequest) -> ExecuteActionResponse:
        return await to_thread.run_sync(
            execute_action_sync, http_request, request,
            abandon_on_cancel=False, limiter=action_execution_slot,
        )

    def execute_action_sync(http_request: Request, request: ExecuteActionRequest) -> ExecuteActionResponse:
        request_context = enforce_public_security(
            route_path='/actions/execute',
            request_context=RequestContext.from_http_request(http_request, metadata={'route': '/actions/execute'}),
            body=request.model_dump(),
            http_request=http_request,
        )
        try:
            request = bind_verified_owner_action_provenance(
                request=request,
                request_context=request_context,
                projector=owner_action_draft_projector,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=getattr(exc, 'status_code', 409), detail=str(getattr(exc, 'code', exc))) from exc
        if request.action_type == "sales_pipeline@v1" and request.payload.get("op") == "crm_followup":
            from adapters.api.fastapi.router_support import business_owner_scope

            _, _, business = business_owner_scope(request=http_request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
            if request.payload.get("channel") != "web" or request.payload.get("business_id") != business:
                raise HTTPException(status_code=403, detail="crm_followup_business_scope_required")
        from contracts.action_budget import CRM_OWNER_WORK_FIELDS, owner_cost_coordinates
        crm=request.action_type=="sales_pipeline@v1" and request.payload.get("op") in ("crm_next","crm_ai_draft",*CRM_OWNER_WORK_FIELDS)
        cost_statement=request.action_type=="business_admin@v1" and request.payload.get("op")=="order_cost_statement"
        if crm or cost_statement:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import durable_experiment_owner
            _, crm_tenant, crm_business = business_owner_scope(request=http_request, auth_bundle=auth_bundle)
            if (not durable_experiment_owner(owner_event_store,crm_tenant,crm_business,request_context.actor_id)
                    or request.payload.get("user_id")!=request_context.actor_id or request.payload.get("business_id")!=crm_business or request.payload.get("tenant_id")!=crm_tenant
                    or set(request.payload)!={"tenant_id","business_id","user_id","channel","op","arg"} or request.payload.get("channel")!="web"
                    or request_context.metadata.get("authenticated_principal_kind")!="user"):
                if request.payload.get("op")=="crm_ai_draft": return ExecuteActionResponse(status="blocked",action_type=request.action_type,reason="crm_ai_owner_required")
                raise HTTPException(403,request.payload["op"]+"_owner_required")
            if cost_statement and owner_cost_coordinates(request.action_type,request.payload) is None: raise HTTPException(422,"cost_statement_invalid")
            if request.payload["op"] == "crm_note":
                import json

                from application.lead.registry import owner_note_text
                try:
                    note_args = json.loads(request.payload.get("arg", ""))
                    valid_note = owner_note_text(note_args.get("note")) if set(note_args) == {"lead_id","expected_updated_at_ms","note"} else None
                except (ValueError, AttributeError, TypeError):
                    valid_note = None
                if valid_note is None:
                    raise HTTPException(422, "crm_note_sensitive_or_invalid")
        # Stand finding: a business-bound owner key could submit another business's business_id within the tenant.
        principal_business = str(request_context.metadata.get('authenticated_business_id') or '').strip()
        claimed_business = str((request.payload or {}).get('business_id') or '').strip()
        if principal_business and (claimed_business not in ('', principal_business)
                or request.action_type == 'admin_set_perm@v1'
                or request.action_type == 'admin_set_role@v1' and (claimed_business != principal_business
                    or request.payload.get('admin_id') != request_context.actor_id)):
            raise HTTPException(status_code=403, detail='api_business_scope_violation')
        from contracts.action_budget import (
            AD_BUDGET_WRITE_OPS,
            AD_FUNDING_READBACK_OPS,
            EXPERIMENT_DRAFT_ACTIONS,
            OWNER_PUBLICATION_OPS,
            allowed_experiment_command,
            owner_booking_coordinates,
            owner_publication_coordinates,
            program_completion_coordinates,
            qualification_draft_requested,
        )
        funding = request.action_type == "business_admin@v1" and isinstance(request.payload.get("op"), str) and request.payload["op"] in AD_BUDGET_WRITE_OPS | AD_FUNDING_READBACK_OPS
        if funding:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import durable_experiment_owner
            _, funding_tenant, funding_business = business_owner_scope(request=http_request, auth_bundle=auth_bundle)
            if (not durable_experiment_owner(owner_event_store, funding_tenant, funding_business, request_context.actor_id)
                    or request.payload.get("channel") != "web" or request.payload.get("user_id") != request_context.actor_id or request.payload.get("business_id") != funding_business):
                raise HTTPException(403, "advertising_owner_required")
        booking=request.action_type=="bookings@v1"
        if booking:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import durable_experiment_owner
            _,booking_tenant,booking_business=business_owner_scope(request=http_request,auth_bundle=auth_bundle)
            if (not durable_experiment_owner(owner_event_store,booking_tenant,booking_business,request_context.actor_id)
                    or request.payload.get("user_id")!=request_context.actor_id or request.payload.get("business_id")!=booking_business or owner_booking_coordinates(request.action_type,request.payload) is None):
                raise HTTPException(403,"booking_owner_required")
        publication=request.action_type=="business_admin@v1" and isinstance(request.payload.get("op"),str) and request.payload["op"] in OWNER_PUBLICATION_OPS
        if publication:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import durable_experiment_owner
            _,publication_tenant,publication_business=business_owner_scope(request=http_request,auth_bundle=auth_bundle)
            if request_context.metadata.get("authenticated_principal_kind")!="user" or not durable_experiment_owner(owner_event_store,publication_tenant,publication_business,request_context.actor_id) or request.payload.get("user_id")!=request_context.actor_id or request.payload.get("business_id")!=publication_business or owner_publication_coordinates(request.action_type,request.payload) is None: raise HTTPException(403,"publication_owner_required")
        program_completion = request.action_type == "business_admin@v1" and request.payload.get("op") == "program_lesson_complete"
        if program_completion or request.action_type in EXPERIMENT_DRAFT_ACTIONS:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import (
                durable_experiment_owner,
                verify_experiment_draft,
                verify_program_completion,
            )
            from config.env_flags import env_bool

            _, tenant, business = business_owner_scope(request=http_request, auth_bundle=auth_bundle, required_scope="provider_control_plane")
            owner = durable_experiment_owner(owner_event_store, tenant, business, request_context.actor_id)
            if program_completion:
                if (not owner or not env_bool("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", False) or program_completion_coordinates(request.action_type, request.payload) is None
                        or request.payload.get("user_id") != request_context.actor_id or request.payload.get("business_id") != business):
                    raise HTTPException(403, "program_completion_owner_required")
            elif (not owner or request.action_type == "create_experiment@v1" and request.payload.get("draft_only") is not True
                    or request.action_type != "create_experiment@v1" and not allowed_experiment_command(request.action_type, request.payload)):
                raise HTTPException(403, "experiment_draft_owner_required")
            if request.action_type == "create_experiment@v1" and qualification_draft_requested(request.payload) and (qualification_draft_guard is None or not qualification_draft_guard(tenant, business, request.payload)):
                raise HTTPException(409, "qualification_proposal_stale_or_invalid")
        idempotency_key = http_request.headers.get('x-idempotency-key') or http_request.headers.get('idempotency-key')
        action_id = http_request.headers.get('x-action-id') or http_request.headers.get('action-id')
        market_goal = request.payload.get("goal")
        market_growth = request.action_type == "growth_strategy_generate@v1" and isinstance(market_goal, dict) and bool({"market_evidence_id","mature_qualification_fingerprint"} & set(market_goal))
        if market_growth:
            from adapters.api.fastapi.router_support import business_owner_scope
            from application.decisioning.authenticated_command import (
                current_growth_advisory_hint,
                durable_experiment_owner,
                verify_growth_advisory,
            )
            from contracts.action_budget import owner_growth_review_key

            _, tenant, business = business_owner_scope(request=http_request, auth_bundle=auth_bundle)
            key = owner_growth_review_key(market_goal)
            if (("mature_qualification_fingerprint" in market_goal and request_context.metadata.get("authenticated_principal_kind") != "user") or not durable_experiment_owner(owner_event_store, tenant, business, request_context.actor_id)
                    or request.payload.get("user_id") != request_context.actor_id or request.payload.get("business_id") != business
                    or request.payload.get("channel") != "web" or set(request.payload) != {"tenant_id", "business_id", "user_id", "channel", "goal"}
                    or not key or action_id != key or idempotency_key != key):
                raise HTTPException(403, "market_growth_owner_or_key_required")
            if current_growth_advisory_hint(owner_event_store, tenant, business, market_goal) is None:
                raise HTTPException(409, "market_growth_selection_changed")
        result = handlers.execute_action(
            request,
            request_context=request_context,
            idempotency_key=idempotency_key,
            action_id=action_id,
        )
        if (crm or cost_statement) and result.status=="verified" and (not callable(crm_replay_guard) or not crm_replay_guard(crm_tenant,crm_business,request_context.actor_id,request.payload,result.details)):
            return result.model_copy(update={"status":"unverified","reason":"cost_statement_readback_mismatch" if cost_statement else "crm_readback_mismatch","details":{}})
        if publication and result.status=="verified":
            from application.business_flows.publications import verify_owner_publication
            if not verify_owner_publication(owner_event_store,publication_tenant,publication_business,request_context.actor_id,request.payload,result.details): return result.model_copy(update={"status":"unverified","reason":"publication_readback_mismatch","details":{}})
        if booking and result.status=="verified":
            from application.business_flows.owner_booking_journey import verify_owner_booking
            if not verify_owner_booking(owner_event_store,booking_tenant,booking_business,request_context.actor_id,request.payload,result.details):
                return result.model_copy(update={"status":"unverified","reason":"booking_readback_mismatch","details":{}})
        if funding and result.status == "verified":
            from application.business_flows.ad_proposals import verify_ad_funding_readback
            if not verify_ad_funding_readback(owner_event_store, funding_tenant, funding_business, request_context.actor_id, request.payload, result.details, direct_resolver=direct_resolver):
                return result.model_copy(update={"status": "unverified", "reason": "advertising_readback_mismatch", "details": {}})
        if (request.action_type in EXPERIMENT_DRAFT_ACTIONS and result.status == "verified"
                and not verify_experiment_draft(owner_event_store, tenant, business, request_context.actor_id, request.payload, result.details, action=request.action_type)):
            return result.model_copy(update={"status": "unverified", "reason": "experiment_draft_readback_mismatch", "details": {}})
        if (program_completion and result.status == "verified" and not verify_program_completion(
                owner_event_store, tenant, business, request_context.actor_id, request.payload, result.details)):
            return result.model_copy(update={"status": "unverified", "reason": "program_completion_readback_mismatch", "details": {}})
        if market_growth and result.status == "verified" and not verify_growth_advisory(owner_event_store, tenant, business, request_context.actor_id, request.payload, result.details):
            return result.model_copy(update={"status":"unverified", "reason":"market_growth_readback_mismatch", "details":{}})
        return result

    @router.post('/goals/execute', response_model=ExecuteGoalResponse)
    def execute_goal(http_request: Request, request: ExecuteGoalRequest) -> ExecuteGoalResponse:
        request_context = enforce_public_security(
            route_path='/goals/execute',
            request_context=RequestContext.from_http_request(http_request, metadata={'route': '/goals/execute'}),
            body=request.model_dump(),
            http_request=http_request,
        )
        trusted_agent_id = str(request_context.metadata.get('authenticated_agent_id') or '').strip() or None
        if trusted_agent_id is None:
            return headless_handlers.execute_goal(request)
        return headless_handlers.execute_goal(request, agent_id=trusted_agent_id)

    @router.post('/baselines/promote', response_model=PromoteBaselineResponse)
    def promote_baseline(http_request: Request, request: PromoteBaselineRequest) -> PromoteBaselineResponse:
        enforce_public_security(route_path='/baselines/promote', request_context=RequestContext.from_http_request(http_request, metadata={'route': '/baselines/promote'}), body=request.model_dump(), http_request=http_request)
        return governance_handlers.promote_baseline(request)

    @router.post('/baselines/select', response_model=SelectBaselineResponse)
    def select_baseline(http_request: Request, request: SelectBaselineRequest) -> SelectBaselineResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/baselines/select'})
        enforce_public_security(route_path='/baselines/select', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_handlers.select_baseline(request)

    @router.post('/drift/audit', response_model=DriftAuditResponse)
    def audit_drift(http_request: Request, request: DriftAuditRequest) -> DriftAuditResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/drift/audit'})
        enforce_public_security(route_path='/drift/audit', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_handlers.audit_drift(request)

    @router.post('/baselines/rollback', response_model=RollbackBaselineResponse)
    def rollback_baseline(http_request: Request, request: RollbackBaselineRequest) -> RollbackBaselineResponse:
        enforce_public_security(route_path='/baselines/rollback', request_context=RequestContext.from_http_request(http_request, metadata={'route': '/baselines/rollback'}), body=request.model_dump(), http_request=http_request)
        return governance_handlers.rollback_baseline(request)

    @router.post('/business-memory/get', response_model=BusinessMemoryResponse)
    def get_business_memory(http_request: Request, request: BusinessMemoryGetRequest) -> BusinessMemoryResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/business-memory/get'})
        enforce_public_security(route_path='/business-memory/get', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return business_memory_handlers.get_memory(request)

    @router.post('/business-memory/summary', response_model=BusinessMemorySummaryResponse, response_model_exclude_unset=True)
    def get_business_memory_summary(http_request: Request, request: BusinessMemorySummaryRequest) -> BusinessMemorySummaryResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/business-memory/summary'})
        enforce_public_security(route_path='/business-memory/summary', request_context=request_context, body=request.model_dump(exclude_none=True), http_request=http_request)
        return business_memory_handlers.get_summary(request)

    @router.post('/business-memory/recent-runs', response_model=BusinessMemoryRecentRunsResponse)
    def get_business_memory_recent_runs(http_request: Request, request: BusinessMemoryRecentRunsRequest) -> BusinessMemoryRecentRunsResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/business-memory/recent-runs'})
        enforce_public_security(route_path='/business-memory/recent-runs', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return business_memory_handlers.get_recent_runs(request)

    @router.post('/business-memory/failures', response_model=BusinessMemoryPatternsResponse)
    def get_business_memory_failures(http_request: Request, request: BusinessMemorySummaryRequest) -> BusinessMemoryPatternsResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/business-memory/failures'})
        enforce_public_security(route_path='/business-memory/failures', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return business_memory_handlers.get_failures(request)

    @router.post('/business-memory/wins', response_model=BusinessMemoryPatternsResponse)
    def get_business_memory_wins(http_request: Request, request: BusinessMemorySummaryRequest) -> BusinessMemoryPatternsResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/business-memory/wins'})
        enforce_public_security(route_path='/business-memory/wins', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return business_memory_handlers.get_wins(request)

    @router.post('/governance/rollback-recommendation', response_model=RollbackRecommendationResponse)
    def rollback_recommendation(http_request: Request, request: RollbackRecommendationRequest) -> RollbackRecommendationResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/rollback-recommendation'})
        enforce_public_security(route_path='/governance/rollback-recommendation', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.rollback_recommendation(request)

    @router.post('/governance/joined-history', response_model=JoinedHistoryResponse)
    def joined_history(http_request: Request, request: JoinedHistoryRequest) -> JoinedHistoryResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/joined-history'})
        enforce_public_security(route_path='/governance/joined-history', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.joined_history(request)

    @router.post('/governance/verify-promotion-evidence', response_model=PromotionEvidenceVerifyResponse)
    def verify_promotion_evidence(http_request: Request, request: PromotionEvidenceVerifyRequest) -> PromotionEvidenceVerifyResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/verify-promotion-evidence'})
        enforce_public_security(route_path='/governance/verify-promotion-evidence', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.verify_promotion_evidence(request)

    @router.post('/governance/promote-scenario', response_model=PromoteScenarioBaselineResponse)
    def promote_scenario_baseline(http_request: Request, request: PromoteScenarioBaselineRequest) -> PromoteScenarioBaselineResponse:
        enforce_public_security(route_path='/governance/promote-scenario', request_context=RequestContext.from_http_request(http_request, metadata={'route': '/governance/promote-scenario'}), body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.promote_best_for_scenario(request)

    @router.post('/governance/rollback-timeline', response_model=RollbackTimelineResponse)
    def governance_rollback_timeline(http_request: Request, request: RollbackTimelineRequest) -> RollbackTimelineResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/rollback-timeline'})
        enforce_public_security(route_path='/governance/rollback-timeline', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.rollback_timeline(request)

    @router.post('/governance/drift-trend', response_model=DriftTrendResponse)
    def governance_drift_trend(http_request: Request, request: DriftTrendRequest) -> DriftTrendResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/drift-trend'})
        enforce_public_security(route_path='/governance/drift-trend', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.drift_trend(request)

    @router.post('/governance/business-memory-summary', response_model=BusinessMemoryGovernanceSummaryResponse)
    def governance_business_memory_summary(http_request: Request, request: BusinessMemoryGovernanceSummaryRequest) -> BusinessMemoryGovernanceSummaryResponse:
        request_context = RequestContext.from_http_request(http_request, metadata={'route': '/governance/business-memory-summary'})
        enforce_public_security(route_path='/governance/business-memory-summary', request_context=request_context, body=request.model_dump(), http_request=http_request)
        return governance_advanced_handlers.business_memory_summary(request)
