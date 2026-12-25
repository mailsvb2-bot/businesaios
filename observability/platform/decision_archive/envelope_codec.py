"""Common signed-envelope codec for every durable decision archive backend."""
from __future__ import annotations

import importlib
from datetime import UTC, datetime
from typing import Any

from contracts.tenant_identity import require_tenant_id
from core.utils.canonical import payload_hash as canonical_payload_hash
from kernel.decision_crypto import assert_envelope_signature_surface, signed_material_for_archive
from storage.tenant_partitioning import build_partition_key


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _materialize_archive_payload(env: Any) -> dict[str, Any]:
    assert_envelope_signature_surface(env)
    signed = signed_material_for_archive(env)
    return {
        "decision": dict(env.decision.__dict__),
        "payload_hash": signed["payload_hash"],
        "signature": signed["signature"],
        "kid": signed["kid"],
        "envelope_version": int(getattr(env, "envelope_version", 1)),
        "policy_version": getattr(env, "policy_version", None),
        "rollout_group": getattr(env, "rollout_group", None),
        "canary_flag": bool(getattr(env, "canary_flag", False)),
        "signature_alg": signed["signature_alg"],
    }


def _archive_scope(env: Any, default_tenant: str) -> tuple[bool, str, str]:
    decision = env.decision
    immutable = decision.policy_id == "authenticated-api-command@v1"
    if immutable or str(decision.decision_id).startswith("api-command:"):
        tenant = require_tenant_id(decision.payload.get("tenant_id"))
        if (not immutable or decision.decision_id != f"api-command:{tenant}:{decision.payload.get('action_id')}"
                or default_tenant not in {"global", tenant}):
            raise RuntimeError("AUTHENTICATED_DECISION_ARCHIVE_SCOPE")
    else:
        tenant = default_tenant
    return immutable, tenant, build_partition_key(tenant, scope="decision_archive")


def _rebuild_envelope(data: dict[str, Any]) -> Any:
    mod = importlib.import_module("core.ai.decision")
    Decision = mod.Decision
    DecisionEnvelope = mod.DecisionEnvelope
    decision = Decision(**data["decision"])
    payload_hash_value = str(data.get("payload_hash", "") or "")
    if not payload_hash_value:
        payload_hash_value = canonical_payload_hash(getattr(decision, "payload", {}) or {})
    return DecisionEnvelope(
        decision=decision,
        payload_hash=payload_hash_value,
        signature=data["signature"],
        kid=data["kid"],
        envelope_version=int(data.get("envelope_version", 1)),
        policy_version=data.get("policy_version"),
        rollout_group=data.get("rollout_group"),
        canary_flag=bool(data.get("canary_flag", False)),
    )
