from __future__ import annotations

from runtime.service_names import RuntimeServiceName

from demand_os.demand_os_registry import DemandOsRegistry
from demand_os.demand_os_readiness import evaluate_readiness
from demand_os.demand_os_service import DemandOperatingSystemService


def boot_demand_os(registry: DemandOsRegistry) -> DemandOperatingSystemService:
    components = registry.snapshot()
    readiness = evaluate_readiness(components)
    if not readiness.ready:
        raise RuntimeError(readiness.reason)
    return DemandOperatingSystemService(
        demand_capture_service=registry.require('demand_capture_service'),
        client_intent_builder=registry.require('client_intent_builder'),
        business_live_state_builder=registry.require('business_live_state_builder'),
        business_directory=registry.require('business_directory'),
        match_engine=registry.require('match_engine'),
        demand_router=registry.require('demand_router'),
        demand_decision_publisher=None,
        decision_core=registry.require(RuntimeServiceName.DECISION_CORE),
        executor=registry.require(RuntimeServiceName.ACTION_EXECUTOR),
        tenant_id=registry.require('tenant_id'),
        demand_gravity_model=components.get('demand_gravity_model'),
        lead_outcome_registry=components.get('lead_outcome_registry'),
        closed_loop_optimizer=components.get('closed_loop_optimizer'),
        event_log=components.get('event_log'),
    )


def build_runtime_demand_os(*, core, executor, event_store, tenant_id, state_snapshot_store):
    """Compose the demand facade with existing runtime owners; no demo feeds."""
    from demand_capture.demand_capture_service import DemandCaptureService
    from intent.client_intent_builder import ClientIntentBuilder
    from matching.match_engine import MatchEngine
    from routing.demand_router import DemandRouter
    from supply_directory.business_directory import BusinessDirectory
    from supply_state import BusinessLiveStateBuilder
    from lead_outcomes import LeadOutcomeRegistry
    from runtime.platform.client_outcome_persistence import ClientOutcomePersistenceOwner

    if event_store is None or state_snapshot_store is None:
        raise ValueError('canonical demand data owners required')
    directory = BusinessDirectory.from_event_store(event_store=event_store, tenant_id=tenant_id)
    state_builder = BusinessLiveStateBuilder(event_store=event_store, tenant_id=tenant_id,
                                            state_snapshot_store=state_snapshot_store)
    registry = DemandOsRegistry()
    for name, value in (
        ('tenant_id', tenant_id),
        ('lead_outcome_registry', LeadOutcomeRegistry(backend=ClientOutcomePersistenceOwner.default().registry(f'lead_outcome:{tenant_id}'))),
        ('demand_capture_service', DemandCaptureService()),
        ('client_intent_builder', ClientIntentBuilder()),
        ('business_live_state_builder', state_builder),
        ('business_directory', directory),
        ('match_engine', MatchEngine()),
        ('demand_router', DemandRouter(business_directory=directory, business_live_state_builder=state_builder)),
        (RuntimeServiceName.DECISION_CORE, core),
        (RuntimeServiceName.ACTION_EXECUTOR, executor),
    ):
        registry.register(name, value)
    return boot_demand_os(registry)
