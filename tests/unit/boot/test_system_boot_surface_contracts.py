from boot.app_boot import boot_application
from boot.bootstrap_config_surface import build_bootstrap_config_surface
from boot.http_boot import boot_http_app
from boot.http_boot_surface import build_http_boot_surface
from boot.system_boot_surface import build_system_boot_surface


def test_system_boot_surface_builds_app_and_http_from_single_owner() -> None:
    surface = build_system_boot_surface()
    snapshot = surface.snapshot()
    assert snapshot["http_app_type"] == "FastAPI"
    assert snapshot["dependency_container_type"] == "FastAPIDependencyContainer"
    assert snapshot["decision_application_type"] == type(surface.result.decision_application).__name__
    assert "runtime_services" not in snapshot
    assert snapshot["runtime_service_names"] == surface.app_boot_surface.runtime_service_names


def test_legacy_boot_shims_delegate_to_system_boot_surface() -> None:
    booted = boot_application()
    http_app = boot_http_app()
    assert hasattr(booted, "decision_application")
    assert type(http_app).__name__ == "FastAPI"


def test_http_boot_surface_reuses_explicit_system_surface() -> None:
    config = build_bootstrap_config_surface()
    system_surface = build_system_boot_surface(config_surface=config)
    http_surface = build_http_boot_surface(system_surface=system_surface)
    assert http_surface.app_boot_surface is system_surface.app_boot_surface
    assert http_surface.dependency_container is system_surface.dependency_container
    assert http_surface.config_surface is config


class _CanonicalBusinessEventStoreStub:
    def append_event(self, event: dict) -> None:
        return None

    def iter_events(
        self,
        *,
        tenant_id: str,
        start_ms: int,
        end_ms: int | None = None,
        user_id: str | None = None,
        event_type: str | None = None,
    ):
        return ()

    def count_events(
        self,
        *,
        tenant_id: str,
        start_ms: int,
        end_ms: int,
        user_id: str | None = None,
        event_type: str | None = None,
    ) -> int:
        return 0


class _ClosableBusinessEventStoreStack:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_system_boot_surface_reuses_existing_marketing_composer_for_agent(monkeypatch) -> None:
    from bootstrap import system_builder_steps

    composer = object()
    observed = {}

    def build_components(*, settings, event_store, event_log, logging_mod, composer=None):
        observed["composer"] = composer
        return {"marketing_llm_composer": composer, "marketing_llm": object()}

    monkeypatch.setattr(system_builder_steps, "build_marketing_llm_components", build_components)
    surface = build_system_boot_surface(
        shared_observability={
            "canonical_business_event_store": _CanonicalBusinessEventStoreStub(),
            "marketing_llm_composer": composer,
        }
    )
    assert observed["composer"] is composer
    assert surface.dependency_container is not None


def test_system_boot_surface_wires_and_owns_canonical_business_event_store(monkeypatch) -> None:
    from runtime.business_autonomy import ontology_runtime

    event_store = _CanonicalBusinessEventStoreStub()
    stack = _ClosableBusinessEventStoreStack()
    monkeypatch.setattr(
        ontology_runtime,
        "build_canonical_ontology_event_store",
        lambda _existing: (event_store, stack),
    )

    surface = build_system_boot_surface()

    assert surface.dependency_container.canonical_business_event_store() is event_store
    assert stack.closed is False

    surface.dependency_container.shutdown()
    assert stack.closed is True


def test_system_boot_readiness_uses_real_shared_observability():
    from adapters.api.fastapi.router_adapter import _resolve_runtime_orchestrator
    from observability.event_bus import EventBus
    from observability.metrics import InMemoryMetrics
    from observability.tracing import Tracer

    surface = build_system_boot_surface()
    container = surface.dependency_container
    action_log = container.action_audit_log()
    decision_log = container.decision_audit_log()
    runtime = _resolve_runtime_orchestrator(
        container, action_audit_log=action_log, decision_audit_log=decision_log,
    )
    for name, kind in (("event_bus", EventBus), ("metrics", InMemoryMetrics), ("tracer", Tracer)):
        service = runtime.services.get(name)
        assert isinstance(service, kind)
        assert service is container.shared_observability[name]
    assert runtime.components.get("action_audit_log") is action_log
    assert runtime.components.get("decision_audit_log") is decision_log


def test_system_boot_shares_api_metrics_with_readiness_and_tenant_registry():
    surface = build_system_boot_surface()
    container = surface.dependency_container
    metrics = container.metrics()
    assert metrics is container.metrics()
    assert metrics is container.shared_observability["metrics"]
    assert metrics.tenant_registry is container.shared_observability["tenant_metrics_registry"]
    metrics.inc("readiness_regression", tenant_id="test-tenant")
    assert container.metrics().snapshot()["counters"]["readiness_regression"] == 1
    assert "readiness_regression" in metrics.tenant_snapshot(tenant_id="test-tenant")
