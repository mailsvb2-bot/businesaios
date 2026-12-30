"""Final owner for system boot surface."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from adapters.api.fastapi.dependencies import FastAPIDependencyContainer
from bootstrap.app_boot_result import AppBootResult
from bootstrap.app_boot_surface import AppBootSurface, build_app_boot_surface
from bootstrap.bootstrap_config_surface import BootstrapConfigSurface, build_bootstrap_config_surface
from bootstrap.runtime_boot import RuntimeBootSurface, build_runtime_boot_surface
from bootstrap.security_boot_surface import SecurityBootSurface, build_security_boot_surface
from entrypoints.api.fastapi_app_factory import create_fastapi_app

CANON_SYSTEM_BOOT_SURFACE_FINAL_OWNER = True
CANON_SYSTEM_BOOT_SURFACE = True
CANON_SYSTEM_BOOT_SURFACE_INTERNAL_SUPPORT = True
CANON_SYSTEM_BOOT_SURFACE_NO_PUBLIC_ENTRYPOINT = True
CANONICAL_OWNER_BOOTSTRAP_PUBLIC_API = "runtime.bootstrap"


@dataclass(frozen=True)
class SystemBootSurface:
    app_boot_surface: AppBootSurface
    dependency_container: FastAPIDependencyContainer
    http_app: object
    config_surface: BootstrapConfigSurface
    security_surface: SecurityBootSurface

    @property
    def result(self) -> AppBootResult:
        return self.app_boot_surface.result

    def snapshot(self) -> dict[str, object]:
        return {
            "startup_events": self.app_boot_surface.startup_events,
            "runtime_service_names": self.app_boot_surface.runtime_service_names,
            "http_app_type": type(self.http_app).__name__,
            "dependency_container_type": type(self.dependency_container).__name__,
            "decision_application_type": type(self.app_boot_surface.result.decision_application).__name__,
            "config": self.config_surface.snapshot(),
            "security": self.security_surface.snapshot(),
        }


def build_system_boot_surface(
    *,
    config_surface: BootstrapConfigSurface | None = None,
    runtime_surface: RuntimeBootSurface | None = None,
    security_surface: SecurityBootSurface | None = None,
    shared_observability: Mapping[str, object] | None = None,
    runtime_executor: object | None = None,
    command_binding: object | None = None,
    command_authority: object | None = None,
) -> SystemBootSurface:
    resolved_config_surface = config_surface or build_bootstrap_config_surface()
    resolved_security_surface = security_surface or (runtime_surface.security_surface if runtime_surface is not None else build_security_boot_surface(config_surface=resolved_config_surface))
    app_boot_surface = build_app_boot_surface(config_surface=resolved_config_surface)
    runtime_surface = runtime_surface or build_runtime_boot_surface(
        config_surface=resolved_config_surface, security_surface=resolved_security_surface,
    )
    resolved_shared = runtime_surface.shared_runtime_payload() | dict(shared_observability or {})

    from observability.metrics import InMemoryMetrics

    metrics = resolved_shared.get("metrics")
    if not isinstance(metrics, InMemoryMetrics):
        raise ValueError("system boot requires canonical API-capable metrics owner")
    if metrics is not runtime_surface.orchestrator.services.get("metrics"):
        raise ValueError("system boot cannot replace runtime metrics owner")
    if metrics.tenant_registry is not resolved_shared.get("tenant_metrics_registry"):
        raise ValueError("system boot metrics tenant registry mismatch")

    owned_event_store_stack = None
    if resolved_shared.get("canonical_business_event_store") is None:
        from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store

        canonical_event_store, owned_event_store_stack = build_canonical_ontology_event_store(None)
        resolved_shared["canonical_business_event_store"] = canonical_event_store
        if owned_event_store_stack is not None:
            resolved_shared["canonical_business_event_store_stack"] = (
                owned_event_store_stack
            )

    execution_scope, worker_owned_action_dispatch = None, False
    if any(value is not None for value in (runtime_executor, command_binding, command_authority)):
        from runtime.service_names import RuntimeServiceName
        if (runtime_executor is None or command_binding is None or not callable(command_authority)
                or runtime_executor._runtime_infra.event_store is not resolved_shared["canonical_business_event_store"]
                or command_binding.snapshot_store is not runtime_executor._snapshot_store):
            raise RuntimeError("runtime_command_owner_shared_store_binding_required")
        execution_scope = app_boot_surface.result.runtime.registry.get(RuntimeServiceName.ACTION_EXECUTOR).bind_runtime(
            runtime_executor=runtime_executor, command_authority=command_authority)
        resolved_shared["authenticated_decision_command_binding"] = command_binding
    elif owned_event_store_stack is not None:
        from bootstrap.authenticated_runtime_dispatch import AuthenticatedTenantRuntimeDispatch
        from runtime.service_names import RuntimeServiceName

        dispatch = AuthenticatedTenantRuntimeDispatch(event_store=resolved_shared["canonical_business_event_store"])
        execution_scope, worker_owned_action_dispatch = app_boot_surface.result.runtime.registry.get(RuntimeServiceName.ACTION_EXECUTOR).bind_tenant_dispatch(dispatch), True
        resolved_shared["authenticated_decision_command_binding"] = dispatch
    if execution_scope is not None:
        # The sovereign registry is process-wide; each HTTP app owns its own
        # store handle. Carry that app's binding only through the existing port.
        application = app_boot_surface.result.decision_application
        port = application.decision_execution_port.scoped(execution_scope)
        result = replace(app_boot_surface.result, decision_application=replace(application, decision_execution_port=port))
        app_boot_surface = replace(app_boot_surface, result=result)
    if resolved_shared.get("marketing_llm") is None:
        import logging

        from bootstrap.system_builder_steps import build_marketing_llm_components

        resolved_shared.update(
            build_marketing_llm_components(
                settings=None,
                event_store=resolved_shared["canonical_business_event_store"],
                event_log=None,
                logging_mod=logging,
                composer=resolved_shared.get("marketing_llm_composer"),
            )
        )
    try:
        dependency_container = FastAPIDependencyContainer(
            boot_result=app_boot_surface.result,
            config_surface=resolved_config_surface,
            shared_observability=resolved_shared, worker_owned_action_dispatch=worker_owned_action_dispatch,
        )
        http_app = create_fastapi_app(
            application_service=app_boot_surface.result.decision_application,
            dependency_container=dependency_container,
        )
    except Exception:
        if owned_event_store_stack is not None:
            owned_event_store_stack.close()
        raise
    return SystemBootSurface(
        app_boot_surface=app_boot_surface,
        dependency_container=dependency_container,
        http_app=http_app,
        config_surface=resolved_config_surface,
        security_surface=resolved_security_surface,
    )


__all__ = ["CANON_SYSTEM_BOOT_SURFACE_FINAL_OWNER", "SystemBootSurface", "build_system_boot_surface"]
