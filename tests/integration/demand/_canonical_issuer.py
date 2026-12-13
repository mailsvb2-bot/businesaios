from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from contracts.matching.delivery_outcome import DeliveryOutcome
from core.ai import set_decision_core_singleton
from core.policies.demand_route_policy import DemandRoutePolicyV1
from demand_capture.demand_capture_service import DemandCaptureService
from demand_learning.closed_loop_optimizer import ClosedLoopOptimizer
from demand_os.demand_os_service import DemandOperatingSystemService
from intent.client_intent_builder import ClientIntentBuilder
from lead_outcomes import LeadOutcomeRegistry
from matching.match_engine import MatchEngine
from routing.demand_router import DemandRouter
from runtime.handlers.demand_route import handle_route_lead
from supply_directory.business_directory import BusinessDirectory
from supply_state.business_live_state_builder import BusinessLiveStateBuilder


class CanonicalDemandPolicyIssuer:
    """Test issuer that delegates all route selection to the Canon policy."""

    def __init__(self) -> None:
        self.states: list[object] = []

    def issue(self, state):
        self.states.append(state)
        proposed = DemandRoutePolicyV1().propose(state)
        session = getattr(state, "session", None) or {}
        request_id = str(session.get("request_id") or "demand-request")
        return SimpleNamespace(
            decision=SimpleNamespace(
                action=proposed.action,
                payload=proposed.payload,
                decision_id=f"signed-demand-route:{request_id}",
                correlation_id=request_id,
            )
        )


def build_registered_demand_policy_issuer() -> CanonicalDemandPolicyIssuer:
    issuer = CanonicalDemandPolicyIssuer()
    set_decision_core_singleton(issuer)
    return issuer


class _TestRouteExecutor:
    """Exercise the production handler with explicit test-only CRM receipts."""

    def __init__(self, dispatcher):
        self.dispatcher = dispatcher

    def execute(self, envelope):
        payload = envelope.decision.payload

        def persist(**kwargs):
            from demand_decision.canonical_decision_bridge import routing_decision_from_signed_envelope
            decision = routing_decision_from_signed_envelope(request_id=payload["request_id"], envelope=envelope)
            request = SimpleNamespace(request_id=decision.request_id)
            delivery = self.dispatcher.dispatch(request=request, decision=decision) if self.dispatcher is not None else DeliveryOutcome(
                request_id=decision.request_id, business_id=decision.selected_business_id,
                delivery_status="delivered", channel="crm", delivered_at_ms=1000,
            )
            return {"ok": delivery.delivery_status in {"delivered", "duplicate"},
                    "status": delivery.delivery_status, "request_id": delivery.request_id,
                    "business_id": delivery.business_id, "channel": delivery.channel,
                    "delivered_at_ms": delivery.delivered_at_ms}

        output = handle_route_lead(payload, SimpleNamespace(persist_routed_lead=persist), envelope)
        return SimpleNamespace(ok=output["ok"], decision_id=envelope.decision.decision_id, output=output)


def build_demand_os_service(
    *,
    directory: BusinessDirectory | None = None,
    dispatcher: Any | None = None,
    registry: LeadOutcomeRegistry | None = None,
    seed_defaults: bool = True,
) -> DemandOperatingSystemService:
    resolved_directory = directory or BusinessDirectory()
    if directory is None and seed_defaults:
        resolved_directory.seed_defaults()
    source_directory = resolved_directory
    resolved_directory = BusinessDirectory()
    for profile in source_directory.list_profiles():
        resolved_directory.add_profile(replace(profile, notification_channels=("crm",)))
    state_builder = BusinessLiveStateBuilder()
    return DemandOperatingSystemService(
        demand_capture_service=DemandCaptureService(),
        client_intent_builder=ClientIntentBuilder(),
        business_live_state_builder=state_builder,
        business_directory=resolved_directory,
        match_engine=MatchEngine(),
        demand_router=DemandRouter(
            business_directory=resolved_directory,
            business_live_state_builder=state_builder,
        ),
        demand_decision_publisher=None,
        decision_core=build_registered_demand_policy_issuer(),
        executor=_TestRouteExecutor(dispatcher),
        tenant_id="test-tenant",
        lead_outcome_registry=registry or LeadOutcomeRegistry(),
        closed_loop_optimizer=ClosedLoopOptimizer(),
    )


__all__ = [
    "CanonicalDemandPolicyIssuer",
    "build_demand_os_service",
    "build_registered_demand_policy_issuer",
]
