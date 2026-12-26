"""Core execution helpers for RuntimeExecutor."""

from __future__ import annotations

import hashlib
from typing import Any

from governance.time_scale import TIME_SCALE_RULES, TimeScale, assert_action_allowed
from kernel.world_state import world_state_from_canonical_bytes


def enforce_safe_mode(*, action: str) -> None:
    try:
        from runtime.safety import is_safe_mode
        if is_safe_mode() and str(action) != "noop@v1":
            raise RuntimeError("SAFE_MODE_FORBIDS_ACTION")
    except ImportError:
        return


def load_world(snapshot_store: Any, snapshot_id: str) -> Any:
    from governance.economic_layer_world import load_world_or_degraded

    return load_world_or_degraded(snapshot_store, str(snapshot_id))


def assert_timescale_allowed(*, action: str, timescale: TimeScale, payload=None) -> None:
    assert_action_allowed(str(action), timescale, payload=payload)
    if not TIME_SCALE_RULES[timescale].allow_side_effects:
        raise RuntimeError(f"Side-effects forbidden on timescale: {timescale}")


def verify_authenticated_command_world(snapshot_store: Any, decision: Any) -> None:
    """An authenticated explicit command must carry the actual signed world,
    never a request-id placeholder or a mutable snapshot from another scope."""
    policy_id = getattr(decision, "policy_id", None)
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise RuntimeError("DECISION_POLICY_ID_REQUIRED")
    if policy_id != "authenticated-api-command@v1":
        return
    raw = snapshot_store.get(decision.snapshot_id) if snapshot_store is not None else None
    if not isinstance(raw, bytes | bytearray):
        raise RuntimeError("AUTHENTICATED_WORLD_MISSING")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != decision.state_hash or decision.snapshot_id != f"api-world-{digest}":
        raise RuntimeError("AUTHENTICATED_WORLD_INTEGRITY")
    world = world_state_from_canonical_bytes(raw)
    body = decision.payload
    if (world.tenant_id != body.get("tenant_id") or world.user_id != body.get("actor_id")
            or str(world.meta.get("business_id") or "") != str(body.get("business_id") or "")):
        raise RuntimeError("AUTHENTICATED_WORLD_SCOPE")
    if not 0 <= int(decision.issued_at_ms) - world.timestamp_ms <= 5 * 60 * 1000:
        raise RuntimeError("AUTHENTICATED_WORLD_STALE")
