"""Authenticated API transport to the process-scoped canonical runtime owner.

The EventLog, DecisionCore singleton and boot registries are process-scoped.
An explicit one-shot worker uses its own tenant binding; the API process never
changes its environment or reconstructs mutable global runtime ownership.
"""
from __future__ import annotations

import re
import time
from contextlib import ExitStack
from typing import Any

from application.decisioning.authenticated_command import (
    AuthenticatedDecisionCommandBinding,
    authorize_authenticated_command,
    verify_crm_next,
    verify_experiment_draft,
    verify_growth_advisory,
    verify_owner_cost_statement,
    verify_program_completion,
)
from bootstrap.boot_phases import boot_phase_10_resolve_storage_and_paths, boot_phase_20_keyring
from core.users.read_model import user_settings, user_timezone_preference
from kernel.decisioning.route_contract import DecisionRouteViolation
from kernel.world_state import WorldStateV1
from runtime.execution.decision_execution_service import execute_authenticated_tenant_worker
from runtime.wiring import build_snapshot_store


def _tenant(value: Any) -> str:
    tenant = str(value or "")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", tenant):
        raise DecisionRouteViolation("authenticated tenant path scope invalid")
    return tenant


def _verify_owner_cost_statement(*args):
    from runtime.executor_api_support import read_historical_order_cost_binding

    return verify_owner_cost_statement(*args, binding_reader=read_historical_order_cost_binding)


class AuthenticatedTenantRuntimeDispatch:
    def __init__(self, *, event_store: Any):
        self.event_store = event_store

    def direct_transport(self, tenant_id):
        from bootstrap.ads_wiring import build_direct_control_plane
        return build_direct_control_plane(_tenant(tenant_id))

    def signed_envelope(self, *, action, payload, request_context, action_id):
        tenant = _tenant(request_context.validated_tenant_id(required=True))
        storage, _, base, env, _ = boot_phase_10_resolve_storage_and_paths(tenant_id=tenant)
        def world(context, body):
            actor = str(context.actor_id or context.subject)
            current = user_settings(self.event_store, tenant_id=tenant, user_id=actor)
            return WorldStateV1(
                schema_version=1, user={"id": actor, "settings": current},
                session={"source": "authenticated_api"}, product={}, economy={},
                timestamp_ms=int(time.time()*1000), tenant_id=tenant, user_id=actor,
                meta={"business_id": body.get("business_id", "")},
            )

        with ExitStack() as stack:
            binding = AuthenticatedDecisionCommandBinding(
                keyring=boot_phase_20_keyring(env), world_state_provider=world,
                snapshot_store=build_snapshot_store(stack, base_dir=base, storage=storage),
            )
            return binding.signed_envelope(action=action, payload=payload,
                                           request_context=request_context, action_id=action_id)

    def verify_crm_readback(self, tenant, business, actor, body, details):
        """Re-read the original signed executed command; never issue or dispatch during cache verification."""
        from core.events.log import EventLog
        from kernel.decision_crypto import (
            assert_envelope_signature_surface,
            load_keyring_secret,
            verify_signed_material,
        )
        from runtime.wiring import load_archived_decision, resolve_storage_config
        try:
            envelope=load_archived_decision(tenant_id=_tenant(tenant),decision_id=details["decision_id"])
            assert_envelope_signature_surface(envelope)
            decision=envelope.decision
            keyring=boot_phase_20_keyring(resolve_storage_config().env)
            cost=body.get("op")=="order_cost_statement"
            verify=_verify_owner_cost_statement if cost else verify_crm_next
            return (decision.action==("business_admin@v1" if cost else "sales_pipeline@v1") and decision.decision_id==details["decision_id"] and decision.correlation_id==details["correlation_id"]
                    and decision.payload.get("actor_id")==actor and decision.payload.get("tenant_id")==tenant and decision.payload.get("business_id")==business
                    and all(decision.payload.get(k)==v for k,v in body.items()) and authorize_authenticated_command(decision,event_store=self.event_store)
                    and verify_signed_material(decision=decision,payload_hash_value=envelope.payload_hash,signature=envelope.signature,kid=envelope.kid,secret=load_keyring_secret(keyring=keyring,kid=envelope.kid))
                    and any(e.get("user_id")==actor and e.get("source")=="runtime_executor" and e.get("correlation_id")==decision.correlation_id and e.get("payload",{}).get("action")==decision.action for e in EventLog(self.event_store,tenant=tenant).get_events(decision.decision_id,"decision_executed"))
                    and verify(self.event_store,tenant,business,actor,decision.payload,details)
                    and authorize_authenticated_command(decision,event_store=self.event_store))
        except (AttributeError,KeyError,ValueError,TypeError,RuntimeError,OSError): return False

    def execute(self, envelope):
        decision = envelope.decision
        base = {"action_type": decision.action, "details": {
            "decision_id": decision.decision_id, "correlation_id": decision.correlation_id}}
        if not authorize_authenticated_command(decision, event_store=self.event_store):
            return {**base, "status": "blocked", "reason": "authenticated_action_operation_not_authorized"}
        tenant = _tenant(decision.payload.get("tenant_id"))
        result = execute_authenticated_tenant_worker(tenant_id=tenant, envelope=envelope)
        if not isinstance(result, dict):
            # Unknown completion cannot authorize another dispatch.
            return {**base, "status": "unverified", "reason": "runtime_tenant_worker_outcome_unknown"}
        details = result.get("details", {})
        if not isinstance(details, dict) or any(details.get(key) != value for key, value in base["details"].items()):
            return {**base, "status": "unverified", "reason": "runtime_tenant_worker_identity_mismatch"}
        if result.get("status") == "verified":
            from contracts.action_budget import (
                EXPERIMENT_DRAFT_ACTIONS,
                allowed_ad_funding_command,
                allowed_owner_cost_command,
                allowed_owner_publication_command,
            )
            if decision.action in EXPERIMENT_DRAFT_ACTIONS:
                verified = verify_experiment_draft(self.event_store, tenant, decision.payload["business_id"],
                    decision.payload["actor_id"], decision.payload, details, action=decision.action)
            elif decision.action == "growth_strategy_generate@v1":
                verified = verify_growth_advisory(self.event_store, tenant, decision.payload["business_id"], decision.payload["actor_id"], decision.payload, details)
            elif decision.action == "sales_pipeline@v1":
                verified = verify_crm_next(self.event_store, tenant, decision.payload["business_id"], decision.payload["actor_id"], decision.payload, details)
            elif allowed_ad_funding_command(decision.action, decision.payload):
                from application.business_flows.ad_proposals import verify_ad_funding_readback
                verified = verify_ad_funding_readback(self.event_store, tenant, decision.payload["business_id"], decision.payload["actor_id"], decision.payload, details, direct_resolver=self.direct_transport)
            elif decision.action=="bookings@v1":
                from application.business_flows.owner_booking_journey import verify_owner_booking
                verified=verify_owner_booking(self.event_store,tenant,decision.payload["business_id"],decision.payload["actor_id"],decision.payload,details)
            elif allowed_owner_publication_command(decision.action,decision.payload):
                from application.business_flows.publications import verify_owner_publication
                verified=verify_owner_publication(self.event_store,tenant,decision.payload["business_id"],decision.payload["actor_id"],decision.payload,details)
            elif allowed_owner_cost_command(decision.action,decision.payload):
                verified=_verify_owner_cost_statement(self.event_store,tenant,decision.payload["business_id"],decision.payload["actor_id"],decision.payload,details)
            elif decision.action == "business_admin@v1":
                verified = verify_program_completion(self.event_store, tenant, decision.payload["business_id"], decision.payload["actor_id"], decision.payload, details)
            else:
                verified = user_timezone_preference(self.event_store, tenant_id=tenant, user_id=decision.payload["actor_id"]) == decision.payload["value"]
            if not verified:
                return {**base, "status": "unverified", "reason": "runtime_tenant_worker_readback_mismatch"}
        return result
