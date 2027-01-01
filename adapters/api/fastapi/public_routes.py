from __future__ import annotations

import inspect
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, status

from adapters.api.fastapi.analytics_routes import register_analytics_routes
from adapters.api.fastapi.business_workspace_acquisition_routes import register_business_workspace_acquisition_routes
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from adapters.api.fastapi.business_workspace_decision_routes import register_business_workspace_decision_routes
from adapters.api.fastapi.business_workspace_discovery_routes import register_business_workspace_discovery_routes
from adapters.api.fastapi.business_workspace_event_landing_routes import (
    register_business_workspace_event_landing_routes,
)
from adapters.api.fastapi.business_workspace_process_routes import register_business_workspace_process_routes
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from adapters.api.fastapi.business_workspace_provider_routes import register_business_workspace_provider_routes
from adapters.api.fastapi.business_workspace_support_case_routes import register_business_workspace_support_case_routes
from adapters.api.fastapi.public_client_outcome_routes import register_public_client_outcome_routes
from adapters.api.fastapi.public_core_routes import register_public_core_routes
from adapters.api.fastapi.public_site_routes import (
    _cta_status_response,
    _cta_submit_response,
    register_public_site_routes,
)
from adapters.api.fastapi.router_support import authorize_request
from application.business_autonomy.provider_catalog import provider_map
from application.business_autonomy.support_case_registry import SupportCaseRegistry
from application.public_site.event_landing_registry import EventLandingRegistry
from crm.customer_registry import CustomerRegistry
from entrypoints.api.owner_action_draft import OwnerActionDraftProjector
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.public_surface_security_guard import PublicSurfaceSecurityGuard
from entrypoints.api.request_context import RequestContext
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime

CANON_FASTAPI_PUBLIC_ROUTES_FINAL_OWNER = True
CANON_PRODUCTION_GUARD_PRINCIPAL_CONTRACT_REQUIRED = True


def _is_test_guard(security_guard: PublicSurfaceSecurityGuard) -> bool:
    source_file = inspect.getsourcefile(type(security_guard))
    if not source_file:
        return False
    return 'tests' in Path(source_file).resolve().parts


def _enforce_security_guard(
    *,
    security_guard: PublicSurfaceSecurityGuard,
    route_path: str,
    request_context: RequestContext,
    body: dict | None,
    principal,
) -> None:
    enforce_parameters = inspect.signature(security_guard.enforce).parameters
    if 'principal' in enforce_parameters:
        security_guard.enforce(
            route_path=route_path,
            request_context=request_context,
            body=body,
            principal=principal,
        )
        return
    if not _is_test_guard(security_guard):
        raise PermissionError('api_security_guard_principal_contract_required')
    security_guard.enforce(
        route_path=route_path,
        request_context=request_context,
        body=body,
    )


def register_public_api_routes(
    *,
    router: APIRouter,
    dependency_container,
    health_handler,
    handlers,
    headless_handlers,
    governance_handlers,
    business_memory_handlers,
    governance_advanced_handlers,
    security_guard: PublicSurfaceSecurityGuard,
    auth_bundle=None,
    tenant_registry=None,
    analytics_handlers=None,
    client_outcome_handlers=None,
    economic_handlers=None,
    process_workspace=None,
    process_request_idempotency=None,
    business_discovery_workspace=None,
    commercial_payment_adapter=None,
    commercial_payment_verifier=None,
    commercial_reversal_reader=None,
    commercial_merchant_id=None,
) -> None:
    if tenant_registry is None and dependency_container is not None:
        tenant_registry = getattr(dependency_container, 'tenant_registry', None)

    def enforce_public_security(
        *,
        route_path: str,
        request_context: RequestContext,
        body: dict | None = None,
        http_request: Request | None = None,
    ) -> RequestContext:
        try:
            principal = None
            if security_guard.requires_external_auth(route_path):
                if auth_bundle is None:
                    raise PermissionError('api_perimeter_auth_unconfigured')
                if http_request is None:
                    raise PermissionError('api_perimeter_request_required')
                request_context, principal = authorize_request(request=http_request, auth_bundle=auth_bundle)
                principal_metadata = dict(getattr(principal, 'metadata', {}) or {})
                principal_business_id = str(principal_metadata.get('business_id') or '').strip()
                principal_kind = str(principal_metadata.get('principal_kind') or '').strip().lower()
                authenticated_agent_id = (
                    str(getattr(principal, 'actor_id', None) or getattr(principal, 'subject', '') or '').strip()
                    if principal_kind == 'service'
                    else ''
                )
                request_context = request_context.with_metadata(
                    route=route_path,
                    **({'authenticated_business_id': principal_business_id} if principal_business_id else {}),
                    **({'authenticated_agent_id': authenticated_agent_id} if authenticated_agent_id else {}),
                )
            _enforce_security_guard(
                security_guard=security_guard,
                route_path=route_path,
                request_context=request_context,
                body=body,
                principal=principal,
            )
        except HTTPException:
            raise
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        return request_context

    def authenticated_tenant(request_context: RequestContext) -> str:
        tenant_id = request_context.validated_tenant_id(required=True)
        assert tenant_id is not None
        return tenant_id

    def raise_boundary_error(exc: Exception) -> None:
        if isinstance(exc, PermissionError):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        if isinstance(exc, KeyError):
            detail = str(exc.args[0] if exc.args else 'not_found')
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail) from exc
        raise exc

    headless_runtime_provider = getattr(headless_handlers, 'runtime_provider', None)
    owner_action_draft_projector = (
        OwnerActionDraftProjector(runtime_provider=headless_runtime_provider)
        if headless_runtime_provider is not None
        else None
    )

    # Optional capability: owner drafts require the canonical store, but
    # perimeter/owner-session routes also support minimal containers.
    store_accessor = getattr(dependency_container, "canonical_business_event_store", None)
    canonical_store = store_accessor() if callable(store_accessor) else None
    direct_resolver = getattr(getattr(dependency_container, "authenticated_decision_command_binding", None), "direct_transport", None)
    qualification_guard = None
    register_public_core_routes(
        router=router,
        health_handler=health_handler,
        handlers=handlers,
        headless_handlers=headless_handlers,
        governance_handlers=governance_handlers,
        business_memory_handlers=business_memory_handlers,
        governance_advanced_handlers=governance_advanced_handlers,
        enforce_public_security=enforce_public_security,
        owner_action_draft_projector=owner_action_draft_projector, auth_bundle=auth_bundle,
        owner_event_store=canonical_store, direct_resolver=direct_resolver, worker_owned_action_dispatch=getattr(dependency_container,"worker_owned_action_dispatch",False) is True,
        crm_replay_guard=getattr(getattr(dependency_container,"authenticated_decision_command_binding",None),"verify_crm_readback",None),
        qualification_draft_guard=lambda tenant, business, payload: bool(qualification_guard and qualification_guard(tenant, business, payload)),
    )
    if dependency_container is not None:
        @router.get('/providers/webhook/{tenant_id}/{business_id}/{provider_key}', tags=['provider-runtime'])
        async def provider_webhook_challenge(tenant_id: str, business_id: str, provider_key: str, request: Request) -> Response:
            provider = provider_map().get(provider_key)
            if provider is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='provider_not_found')
            challenge = ProviderWebhookRuntime(dependency_container.secret_vault).verify_challenge(
                provider=provider,
                tenant_id=tenant_id,
                business_id=business_id,
                mode=request.query_params.get('hub.mode', ''),
                verify_token=request.query_params.get('hub.verify_token', ''),
                challenge=request.query_params.get('hub.challenge', ''),
            )
            if challenge is None:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='provider_webhook_challenge_denied')
            return Response(content=challenge, media_type='text/plain')
    event_store = None
    event_landing_registry = None
    if dependency_container is not None and getattr(dependency_container, 'api_idempotency_store', None) is not None:
        event_store = canonical_store
        if event_store is not None:
            from application.lead.registry import LeadRegistry as _EventLeadRegistry  # P2-45 canonical inquiry owner
            event_landing_registry = EventLandingRegistry(
                event_store=event_store,
                idempotency_store=dependency_container.api_idempotency_store,
                lead_registry=_EventLeadRegistry(event_store=event_store, idempotency_store=dependency_container.api_idempotency_store),
                pii_vault=getattr(dependency_container, 'secret_vault', None),  # P3-45: contact only with reminder consent
            )
    organization_registry = None
    if event_store is not None and dependency_container is not None:
        from application.organization.registry import OrganizationRegistry

        organization_registry = OrganizationRegistry(
            event_store=event_store, idempotency_store=dependency_container.api_idempotency_store,
        )
    register_public_site_routes(
        router=router, enforce_public_security=enforce_public_security,
        auth_bundle=auth_bundle, tenant_registry=tenant_registry,
        event_landing_registry=event_landing_registry, organization_registry=organization_registry,
        workspace_event_store=event_store,
    )
    if auth_bundle is not None:
        if business_discovery_workspace is not None:
            register_business_workspace_discovery_routes(
                router=router,
                auth_bundle=auth_bundle,
                workspace=business_discovery_workspace, event_store=event_store,
            )
        # The owner CRM view and program enrollment share the exact Customer
        # registry/event spine. No shadow customer, provider or decision owner.
        canonical_customers = (
            CustomerRegistry(
                event_store=event_store,
                idempotency_store=dependency_container.api_idempotency_store,
                pii_vault=dependency_container.secret_vault,
            ) if event_landing_registry is not None else None
        )
        canonical_programs = None
        provider_handlers = ProviderAdminRouteHandlers(
            customer_event_store=event_store if canonical_customers is not None else None,
            customer_registry=canonical_customers, programs=lambda: canonical_programs,
        )
        register_business_workspace_provider_routes(
            router=router, auth_bundle=auth_bundle, provider_admin_handlers=provider_handlers,
        )
        if dependency_container is not None and getattr(dependency_container, "api_idempotency_store", None) is not None:
            # Canonical event/idempotency owners only: never invent an isolated
            # support ledger if the application has no durable Event Spine.
            support_event_store = canonical_store
            if support_event_store is not None:
                register_business_workspace_support_case_routes(
                    router=router, auth_bundle=auth_bundle,
                    support_cases=SupportCaseRegistry(
                        event_store=support_event_store,
                        idempotency_store=dependency_container.api_idempotency_store,
                    ),
                )
        if event_landing_registry is not None:
            from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
            from runtime.executor_api_support import build_canonical_program_commerce, read_stored_owner_visual_image
            from runtime.messaging.conversation_registry import ConversationRegistry
            from runtime.messaging.message_registry import MessageRegistry
            (canonical_programs, commercial_purchases, commercial_checkout, commercial_settlement,
             commercial_paid_access) = build_canonical_program_commerce(
                event_store=event_store, idempotency_store=dependency_container.api_idempotency_store,
                canonical_customers=canonical_customers, commercial_payment_adapter=commercial_payment_adapter,
                commercial_payment_verifier=commercial_payment_verifier, commercial_reversal_reader=commercial_reversal_reader,
                commercial_merchant_id=commercial_merchant_id,
            )
            register_business_workspace_program_routes(
                router=router, auth_bundle=auth_bundle,
                provider_admin_handlers=provider_handlers, programs=canonical_programs,
            )
            commercial_context = CommercialJourneyContextReader(
                leads=commercial_purchases.leads,
                customers=canonical_customers,
                conversations=ConversationRegistry(
                    event_store=event_store, idempotency_store=dependency_container.api_idempotency_store,
                    customer_registry=canonical_customers,
                ),
                messages=MessageRegistry(
                    event_store=event_store, idempotency_store=dependency_container.api_idempotency_store,
                ),
                programs=commercial_purchases.programs,
                orders=commercial_purchases.orders,
                invoices=commercial_purchases.invoices,
                checkouts=commercial_checkout,
                paid_access=commercial_paid_access,
            )
            from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
            event_landing_registry.commercial_context = commercial_context
            event_landing_registry.commercial_ingress = CommercialIngressCoordinator(
                customers=canonical_customers, leads=commercial_purchases.leads,
                conversations=commercial_context._conversations, messages=commercial_context._messages)
            from adapters.api.fastapi.business_workspace_commercial_routes import qualification_draft_current
            from application.partner.registry import PartnerRegistry

            def qualification_guard(tenant, business, payload):
                return qualification_draft_current(commercial_purchases, commercial_checkout, commercial_paid_access, tenant, business, payload)

            register_business_workspace_commercial_routes(
                router=router, auth_bundle=auth_bundle,
                purchases=commercial_purchases, checkout=commercial_checkout,
                context_reader=commercial_context, settlement=commercial_settlement,
                paid_access=commercial_paid_access,
                provider_handlers=provider_handlers,
                scene_agent=getattr(dependency_container, "marketing_llm_agent", lambda: None)(),
                event_store=event_store, visual_asset_reader=read_stored_owner_visual_image,
                partner_registry=PartnerRegistry(
                    event_store=event_store,
                    idempotency_store=dependency_container.api_idempotency_store,
                ),
            )
        if event_landing_registry is not None:
            register_business_workspace_event_landing_routes(
                router=router, auth_bundle=auth_bundle,
                event_landing_registry=event_landing_registry,
            )
        register_business_workspace_acquisition_routes(router=router, auth_bundle=auth_bundle, event_store=event_store,
            evidence_store=getattr(dependency_container, "canonical_evidence_store", lambda: None)(), direct_resolver=direct_resolver, event_landing_registry=event_landing_registry)
        if event_store is not None:
            from adapters.api.fastapi.business_workspace_publication_routes import register_publication_calendar

            register_publication_calendar(router=router, auth_bundle=auth_bundle, event_store=event_store)
        if owner_action_draft_projector is not None:
            register_business_workspace_decision_routes(
                router=router,
                auth_bundle=auth_bundle,
                projector=owner_action_draft_projector,
                event_store=event_store,
            )
        if process_workspace is not None and process_request_idempotency is not None and headless_handlers is not None:
            register_business_workspace_process_routes(
                router=router, auth_bundle=auth_bundle, workspace=process_workspace, headless_handlers=headless_handlers,
                request_idempotency=process_request_idempotency, enforce_public_security=enforce_public_security,
            )
    register_public_client_outcome_routes(
        router=router,
        client_outcome_handlers=client_outcome_handlers,
        economic_handlers=economic_handlers,
        enforce_public_security=enforce_public_security,
        authenticated_tenant=authenticated_tenant,
        raise_boundary_error=raise_boundary_error,
    )
    if analytics_handlers is not None:
        register_analytics_routes(
            router=router,
            analytics_handlers=analytics_handlers,
            security_guard=security_guard,
            auth_bundle=auth_bundle,
        )


__all__ = [
    'CANON_FASTAPI_PUBLIC_ROUTES_FINAL_OWNER',
    'CANON_PRODUCTION_GUARD_PRINCIPAL_CONTRACT_REQUIRED',
    '_cta_status_response',
    '_cta_submit_response',
    'register_public_api_routes',
]
