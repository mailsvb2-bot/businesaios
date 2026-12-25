from __future__ import annotations

from contextlib import AsyncExitStack

from fastapi import APIRouter
from starlette.types import Receive, Scope, Send

from adapters.api.fastapi.control_plane_routes import register_control_plane_routes
from adapters.api.fastapi.dependencies import FastAPIDependencyContainer, _resolve_runtime_infra
from adapters.api.fastapi.network_side_effects_routes import register_network_side_effects_routes
from adapters.api.fastapi.provider_truth_matrix_routes import register_provider_truth_matrix_routes
from adapters.api.fastapi.public_routes import register_public_api_routes
from adapters.api.fastapi.router_support import (
    build_auth_bundle,
    build_webhook_verifier,
    resolve_metrics,
)
from adapters.api.fastapi.router_support import (
    tenant_registry_has_records as tenant_registry_has_records,
)
from application.business_constraint import BusinessConstraintRegistry
from application.business_discovery.ingress import (
    OwnerBusinessAssertionIngress,
    ProviderBusinessObservationIngress,
)
from application.business_discovery.workspace import (
    BusinessDiscoveryWorkspace,
    LegacyOnboardingEventReader,
    LegacyOnboardingMigrator,
)
from application.business_goal import BusinessGoalRegistry
from application.process_discovery import (
    CanonicalBlueprintLedger,
    CanonicalProcessEvidenceStore,
    CanonicalProcessMeasurementSource,
    CanonicalProcessWorkspace,
    DiscoverBuildMeasureService,
    ProcessRequestIdempotency,
)
from entrypoints.api.admin_route_handlers import AdminRouteHandlers
from entrypoints.api.analytics_ops_route_handlers import AnalyticsOpsRouteHandlers
from entrypoints.api.analytics_route_handlers import AnalyticsRouteHandlers
from entrypoints.api.analytics_signed_export_route_handlers import AnalyticsSignedExportRouteHandlers
from entrypoints.api.approval_route_handlers import ApprovalRouteHandlers
from entrypoints.api.audit_route_handlers import AuditRouteHandlers
from entrypoints.api.authz_dependencies import AuthzDependencyBundle
from entrypoints.api.connector_admin_route_handlers import ConnectorAdminRouteHandlers
from entrypoints.api.governance_advanced_route_handlers import GovernanceAdvancedRouteHandlers
from entrypoints.api.governance_route_handlers import GovernanceRouteHandlers
from entrypoints.api.health_handler import HealthHandler
from entrypoints.api.metrics_route_handlers import MetricsRouteHandlers
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.queue_ops_route_handlers import QueueOpsRouteHandlers
from entrypoints.api.rate_limit_dependencies import RateLimitDependencyBundle
from entrypoints.api.runtime_api_bundle import build_runtime_api_bundle
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from entrypoints.api.tenant_route_guards import TenantRouteGuard
from entrypoints.api.webhook_route_handlers import WebhookRouteHandlers
from observability.action_audit_log import build_default_action_audit_log
from observability.decision_audit_log import build_default_decision_audit_log
from tenancy.tenant_policy_store import build_default_tenant_policy_store
from tenancy.tenant_quota_guard import TenantQuotaGuard
from tenancy.tenant_registry import build_default_tenant_registry


class CanonicalAPIRouter(APIRouter):
    """APIRouter with FastAPI AsyncExitStack scope for direct ASGI smoke tests."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get('type') not in {'http', 'websocket'}:
            await super().__call__(scope, receive, send)
            return
        existing_stack = scope.get('fastapi_middleware_astack')
        if isinstance(existing_stack, AsyncExitStack):
            await super().__call__(scope, receive, send)
            return
        async with AsyncExitStack() as stack:
            scope['fastapi_middleware_astack'] = stack
            await super().__call__(scope, receive, send)


CANON_API_FASTAPI_ROUTER_FINAL_OWNER = True


def _looks_like_runtime_orchestrator(value: object | None) -> bool:
    return value is not None and all(hasattr(value, name) for name in ('services', 'components', 'state', 'readiness'))


def _first_present_attr(owner: object | None, *names: str) -> object | None:
    if owner is None:
        return None
    for name in names:
        value = getattr(owner, name, None)
        if value is not None:
            return value
    return None


def _runtime_registry_names(registry: object | None) -> tuple[str, ...]:
    if registry is None:
        return ()
    names = getattr(registry, 'list_service_names', None)
    if callable(names):
        return tuple(str(item) for item in names())
    keys = getattr(registry, 'keys', None)
    if callable(keys):
        return tuple(str(item) for item in keys())
    return ()


def _runtime_registry_service_type(registry: object, name: str) -> str:
    service_type_of = getattr(registry, 'service_type_of', None)
    if callable(service_type_of):
        return str(service_type_of(name))
    return 'service'


def _runtime_registry_get(registry: object, name: str) -> object:
    getter = getattr(registry, 'get', None)
    if not callable(getter):
        raise RuntimeError('runtime registry has no get(name) method')
    return getter(name)


def _project_runtime_registry_to_readiness_orchestrator(
    registry: object, *, dependency_container: FastAPIDependencyContainer,
    action_audit_log: object, decision_audit_log: object,
) -> object | None:
    names = _runtime_registry_names(registry)
    if not names:
        return None

    from runtime.runtime_orchestrator import RuntimeOrchestrator
    from shared.registry import ComponentRegistry, ServiceRegistry

    services = ServiceRegistry()
    components = ComponentRegistry()
    for name in names:
        value = _runtime_registry_get(registry, name)
        service_type = _runtime_registry_service_type(registry, name).strip().lower()
        if service_type in {'component', 'components', 'runtime_component', 'observability_component'}:
            components.register(name, value)
        else:
            services.register(name, value)

    shared = dependency_container.shared_observability or {}
    for name in ('event_bus', 'metrics', 'tracer'):
        value = shared.get(name)
        if name not in services and value is not None:
            services.register(name, value)
    for name, value in (('decision_audit_log', decision_audit_log), ('action_audit_log', action_audit_log)):
        if name not in components and value is not None:
            components.register(name, value)

    orchestrator = RuntimeOrchestrator(services=services, components=components)
    orchestrator.boot()
    return orchestrator


def _resolve_runtime_orchestrator(
    dependency_container: FastAPIDependencyContainer | None, *,
    action_audit_log: object, decision_audit_log: object,
) -> object | None:
    if dependency_container is None:
        return None
    boot_result = dependency_container.boot_result
    runtime = getattr(boot_result, 'runtime', None)
    runtime_infra = _resolve_runtime_infra(boot_result)
    for candidate in (
        getattr(runtime, 'runtime_orchestrator', None),
        getattr(runtime_infra, 'runtime_orchestrator', None) if runtime_infra is not None else None,
        runtime,
    ):
        if _looks_like_runtime_orchestrator(candidate):
            return candidate

    services = _first_present_attr(runtime, 'services', 'service_registry') or _first_present_attr(
        runtime_infra, 'services', 'service_registry'
    )
    components = _first_present_attr(runtime, 'components', 'component_registry') or _first_present_attr(
        runtime_infra, 'components', 'component_registry'
    )
    if services is not None and components is not None:
        from runtime.runtime_orchestrator import RuntimeOrchestrator

        orchestrator = RuntimeOrchestrator(services=services, components=components)
        orchestrator.boot()
        return orchestrator
    registry = getattr(runtime, 'registry', None)
    if registry is not None:
        return _project_runtime_registry_to_readiness_orchestrator(
            registry, dependency_container=dependency_container,
            action_audit_log=action_audit_log, decision_audit_log=decision_audit_log,
        )
    return None


def create_api_router(*, application_service: object, dependency_container: FastAPIDependencyContainer | None = None) -> APIRouter:
    router = CanonicalAPIRouter()
    shared_action_audit_log = dependency_container.action_audit_log() if dependency_container is not None else build_default_action_audit_log()
    shared_decision_audit_log = dependency_container.decision_audit_log() if dependency_container is not None else build_default_decision_audit_log()
    runtime_api_bundle = build_runtime_api_bundle(
        application_service=application_service,
        dependency_container=dependency_container,
        action_audit_log=shared_action_audit_log,
    )
    handler_bundle = runtime_api_bundle.handler_bundle
    handlers = handler_bundle.route_handlers
    runtime_orchestrator = _resolve_runtime_orchestrator(
        dependency_container, action_audit_log=shared_action_audit_log,
        decision_audit_log=shared_decision_audit_log,
    )
    health_handler = HealthHandler(
        application_service=application_service,
        startup_report=dependency_container.startup_events() if dependency_container is not None else (),
        runtime_orchestrator=runtime_orchestrator,
    )
    headless_handlers = handler_bundle.headless_handlers
    governance_handlers = GovernanceRouteHandlers()
    business_memory_handlers = handler_bundle.business_memory_handlers
    client_outcome_handlers = handler_bundle.client_outcome_handlers
    governance_advanced_handlers = GovernanceAdvancedRouteHandlers()

    tenant_registry = dependency_container.tenant_registry if dependency_container is not None else build_default_tenant_registry()
    tenant_policy_store = dependency_container.tenant_policy_store if dependency_container is not None else build_default_tenant_policy_store()
    tenant_quota_guard = dependency_container.tenant_quota_guard if dependency_container is not None else TenantQuotaGuard(policy_store=tenant_policy_store)
    security_bundle = dependency_container.security_owner_bundle() if dependency_container is not None else ApiSecurityOwnerBundle.default()
    auth_bundle = dependency_container.api_auth_bundle if dependency_container is not None and dependency_container.api_auth_bundle is not None else build_auth_bundle(security_bundle=security_bundle)
    authz_bundle = AuthzDependencyBundle.default()
    tenant_guard = TenantRouteGuard(
        tenant_registry=tenant_registry,
        require_active_tenant=True,
        security_guard=security_bundle.api_surface_guard,
    )
    rate_limit_bundle = RateLimitDependencyBundle(tenant_quota_guard=tenant_quota_guard)
    audit_handlers = AuditRouteHandlers(action_audit_log=shared_action_audit_log, decision_audit_log=shared_decision_audit_log)
    approval_handlers = ApprovalRouteHandlers()
    runtime_infra = _resolve_runtime_infra(dependency_container.boot_result) if dependency_container is not None else None
    admin_handlers = AdminRouteHandlers(tenant_registry=tenant_registry, tenant_policy_store=tenant_policy_store,
                                        llm_event_store=getattr(runtime_infra, 'event_store', None), directory_event_store=dependency_container.canonical_business_event_store() if dependency_container is not None else None)
    connector_admin_handlers = ConnectorAdminRouteHandlers()
    approval_completion_handler = None
    if runtime_infra is not None and getattr(runtime_infra, 'settings_gateway', None) is not None:
        from runtime.messaging_policy_alert_dedup_persistent.tenant_mark_sent_service import (
            TenantAwareAlertNotificationMarkSentService,
        )
        from runtime.messaging_policy_alert_dedup_persistent.tenant_store_factory import TenantScopedDedupStoreFactory
        approval_completion_handler = TenantAwareAlertNotificationMarkSentService(store_factory=TenantScopedDedupStoreFactory(settings_gateway=runtime_infra.settings_gateway)).finalize_approval
    provider_admin_handlers = ProviderAdminRouteHandlers(approval_completion_handler=approval_completion_handler, customer_event_store=getattr(runtime_infra, 'event_store', None) if runtime_infra is not None else None)
    metrics_handlers = MetricsRouteHandlers(metrics=resolve_metrics(dependency_container=dependency_container))
    webhook_handlers = WebhookRouteHandlers(
        verifier=build_webhook_verifier(),
        audit_log=shared_action_audit_log,
        security_guard=security_bundle.webhook_surface_guard,
    )
    queue_ops_handlers = QueueOpsRouteHandlers()
    telemetry_event_store = dependency_container.telemetry_event_store() if dependency_container is not None else None
    business_discovery_workspace = None
    if dependency_container is not None:
        canonical_business_event_store = dependency_container.canonical_business_event_store()
        if (
            canonical_business_event_store is not None
            and dependency_container.api_idempotency_store is not None
        ):
            from application.opportunity import OpportunityRegistry
            from runtime.state.state_snapshot_store import build_canonical_state_synthesis_engine

            discovery_state_engine = build_canonical_state_synthesis_engine()
            discovery_evidence_store = dependency_container.canonical_evidence_store()
            discovery_owner_ingress = OwnerBusinessAssertionIngress(
                event_store=canonical_business_event_store,
                evidence_store=discovery_evidence_store,
                state_engine=discovery_state_engine,
                idempotency_store=dependency_container.api_idempotency_store,
            )
            from functools import lru_cache

            from runtime.boot.market_intelligence_boot import build_public_market_read_loop

            @lru_cache(maxsize=1)
            def public_market_loop():
                return build_public_market_read_loop(evidence_store=discovery_evidence_store)

            business_discovery_workspace = BusinessDiscoveryWorkspace(
                ingress=discovery_owner_ingress,
                state_engine=discovery_state_engine,
                public_market_loop_factory=public_market_loop,
                public_market_idempotency_store=dependency_container.api_idempotency_store,
                opportunity_registry=OpportunityRegistry(event_store=canonical_business_event_store,
                    idempotency_store=dependency_container.api_idempotency_store),
                goal_registry=BusinessGoalRegistry(
                    event_store=canonical_business_event_store,
                    idempotency_store=dependency_container.api_idempotency_store,
                ),
                constraint_registry=BusinessConstraintRegistry(
                    event_store=canonical_business_event_store,
                    idempotency_store=dependency_container.api_idempotency_store,
                ),
                provider_observation_ingress=ProviderBusinessObservationIngress(
                    event_store=canonical_business_event_store,
                    evidence_store=discovery_evidence_store,
                    state_engine=discovery_state_engine,
                ),
                legacy_onboarding_reader=LegacyOnboardingEventReader(
                    event_store=canonical_business_event_store,
                ),
                legacy_onboarding_migrator=LegacyOnboardingMigrator(
                    ingress=discovery_owner_ingress,
                ),
            )
    process_workspace = None
    process_request_idempotency = None
    if telemetry_event_store is not None:
        process_evidence_store = CanonicalProcessEvidenceStore(
            telemetry_event_store, dependency_container.canonical_evidence_store()
        )
        process_blueprint_ledger = CanonicalBlueprintLedger(telemetry_event_store)
        def _process_provider_history_reader(*, tenant_id: str, business_id: str, provider_key: str, limit: int = 100):
            payload = provider_admin_handlers.list_provider_sync_history(
                tenant_id=tenant_id, business_id=business_id, provider_key=provider_key, limit=limit,
            )
            return tuple(payload.get('history') or ())
        process_measurement_source = CanonicalProcessMeasurementSource(
            event_store=telemetry_event_store,
            evidence_source=process_evidence_store,
            provider_history_reader=_process_provider_history_reader,
        )
        process_workspace = CanonicalProcessWorkspace(
            service=DiscoverBuildMeasureService(),
            evidence_source=process_evidence_store,
            blueprint_ledger=process_blueprint_ledger,
            measurement_source=process_measurement_source,
            evidence_recorder=process_evidence_store,
            decision_binding_store=process_measurement_source,
        )
        if dependency_container is not None and dependency_container.api_idempotency_store is not None:
            process_request_idempotency = ProcessRequestIdempotency(dependency_container.api_idempotency_store)
    analytics_snapshot_db_path = str(dependency_container.analytics_snapshot_db_path()) if dependency_container is not None else 'runtime/data/analytics_snapshots.sqlite3'
    analytics_manifest_chain_db_path = str(dependency_container.analytics_manifest_chain_db_path()) if dependency_container is not None else 'runtime/data/analytics_manifest_chain.sqlite3'
    analytics_export_root = str(dependency_container.analytics_export_root()) if dependency_container is not None else 'runtime/data/analytics_exports'
    analytics_handlers = AnalyticsRouteHandlers(event_store=telemetry_event_store, snapshot_db_path=analytics_snapshot_db_path) if telemetry_event_store is not None else None
    queue_dispatcher = getattr(runtime_infra, 'job_dispatcher', None) if runtime_infra is not None else None
    queue_bridge = None
    if queue_dispatcher is not None:
        from application.analytics.fleet_queue_job_bridge import AnalyticsFleetQueueJobBridge

        queue_bridge = AnalyticsFleetQueueJobBridge(dispatcher=queue_dispatcher)
    analytics_ops_handlers = AnalyticsOpsRouteHandlers(
        event_store=telemetry_event_store,
        snapshot_db_path=analytics_snapshot_db_path,
        export_root=analytics_export_root,
        queue_bridge=queue_bridge,
    ) if telemetry_event_store is not None else None
    analytics_signed_export_handlers = AnalyticsSignedExportRouteHandlers(
        event_store=telemetry_event_store,
        manifest_chain_db_path=analytics_manifest_chain_db_path,
        export_root=analytics_export_root,
    ) if telemetry_event_store is not None else None

    register_public_api_routes(
        router=router,
        dependency_container=dependency_container,
        health_handler=health_handler,
        handlers=handlers,
        headless_handlers=headless_handlers,
        governance_handlers=governance_handlers,
        business_memory_handlers=business_memory_handlers,
        governance_advanced_handlers=governance_advanced_handlers,
        security_guard=security_bundle.public_surface_guard,
        auth_bundle=auth_bundle,
        analytics_handlers=analytics_handlers,
        client_outcome_handlers=client_outcome_handlers,
        process_workspace=process_workspace,
        process_request_idempotency=process_request_idempotency,
        business_discovery_workspace=business_discovery_workspace,
    )
    register_control_plane_routes(
        router=router,
        auth_bundle=auth_bundle,
        authz_bundle=authz_bundle,
        tenant_guard=tenant_guard,
        rate_limit_bundle=rate_limit_bundle,
        audit_handlers=audit_handlers,
        approval_handlers=approval_handlers,
        admin_handlers=admin_handlers,
        connector_admin_handlers=connector_admin_handlers,
        provider_admin_handlers=provider_admin_handlers,
        metrics_handlers=metrics_handlers,
        webhook_handlers=webhook_handlers,
        queue_ops_handlers=queue_ops_handlers,
        security_guard=security_bundle.control_plane_guard,
        analytics_ops_handlers=analytics_ops_handlers,
        analytics_signed_export_handlers=analytics_signed_export_handlers,
    )
    register_provider_truth_matrix_routes(router=router, auth_bundle=auth_bundle)
    register_network_side_effects_routes(router=router, auth_bundle=auth_bundle)
    return router
