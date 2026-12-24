"""Authenticated API transport to the process-scoped canonical runtime owner.

The EventLog, DecisionCore singleton and boot registries are process-scoped.
An explicit one-shot worker uses its own tenant binding; the API process never
changes its environment or reconstructs mutable global runtime ownership.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from application.decisioning.authenticated_command import (
    AuthenticatedDecisionCommandBinding,
    authorize_authenticated_command,
    verify_experiment_draft,
)
from bootstrap.boot_phases import boot_phase_10_resolve_storage_and_paths, boot_phase_20_keyring
from core.users.read_model import user_settings
from kernel.decision_crypto import decision_envelope_recovery_snapshot
from kernel.decisioning.route_contract import DecisionRouteViolation
from kernel.world_state import WorldStateV1
from runtime.wiring import build_snapshot_store


def _tenant(value: Any) -> str:
    tenant = str(value or "")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", tenant):
        raise DecisionRouteViolation("authenticated tenant path scope invalid")
    return tenant


class AuthenticatedTenantRuntimeDispatch:
    def __init__(self, *, event_store: Any):
        self.event_store = event_store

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

    def execute(self, envelope):
        decision = envelope.decision
        base = {"action_type": decision.action, "details": {
            "decision_id": decision.decision_id, "correlation_id": decision.correlation_id}}
        if not authorize_authenticated_command(decision, event_store=self.event_store):
            return {**base, "status": "blocked", "reason": "authenticated_action_operation_not_authorized"}
        tenant = _tenant(decision.payload.get("tenant_id"))
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "bootstrap.authenticated_runtime_worker"],
                env={**os.environ, "TENANT_ID": tenant}, cwd=Path(__file__).resolve().parents[1],
                input=json.dumps(decision_envelope_recovery_snapshot(envelope)),
                text=True, capture_output=True, timeout=30, check=False,
            )
            result = json.loads(completed.stdout) if completed.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            result = None
        if not isinstance(result, dict):
            # Unknown completion cannot authorize another dispatch.
            return {**base, "status": "unverified", "reason": "runtime_tenant_worker_outcome_unknown"}
        details = result.get("details", {})
        if any(details.get(key) != value for key, value in base["details"].items()):
            return {**base, "status": "unverified", "reason": "runtime_tenant_worker_identity_mismatch"}
        if result.get("status") == "verified":
            if decision.action == "create_experiment@v1":
                verified = verify_experiment_draft(self.event_store, tenant, decision.payload["business_id"],
                    decision.payload["actor_id"], decision.payload, details)
            else:
                verified = user_settings(self.event_store, tenant_id=tenant, user_id=decision.payload["actor_id"]).get("timezone") == decision.payload["value"]
            if not verified:
                return {**base, "status": "unverified", "reason": "runtime_tenant_worker_readback_mismatch"}
        return result
