"""Canonical runtime safety-controls surface.
Runtime code may build action-control services and construct decision/context
records through this module without binding itself to core safety internals.
"""
from __future__ import annotations

from core.runtime.safe_mode import is_safe_mode
from core.safety.controls.action_budget.models import (
    free_budget_class,
    is_budget_free_read_projection,
    is_budget_free_text_message,
    is_routine_reply,
    telegram_action_fingerprint,
    verified_inbound_reply_scope,
    verified_native_inbound_coordinates,
    verified_primary_telegram_actor,
    verified_telegram_idempotency_key,
)
from core.safety.controls.action_context import SafetyActionContext
from core.safety.controls.action_identity import canonical_action_id, canonical_breaker_key
from core.safety.controls.control_result import ControlDecision, ControlStatus
from core.safety.controls.key_registry import SafetyKeyRegistry
from core.safety.controls.observability.event_store import SafetyEvent
from core.safety.controls.profile import (
    PersistentSafetyStoreFactory,
    PersistentSafetyStores,
    SafetyControlProfile,
)
from core.safety.controls.profile import (
    build_default_profile as _build_core_default_profile,
)
from core.safety.controls.service import SafetyControlService
from core.safety.controls.simulation_gate.evidence import SimulationEvidenceVerifier
from core.safety.controls.support.runtime_paths import safety_sqlite_path
from core.safety.operational.runtime_bootstrap import (
    resolve_operational_safety_runtime as resolve_operational_safety_runtime,
)
from runtime.safety.contract import RUNTIME_SAFETY_PUBLIC_API, SAFETY_CONTROLS_CANON


def build_default_profile(
    *args,
    persistent: bool = False,
    persistent_store_factory: PersistentSafetyStoreFactory | None = None,
    **kwargs,
) -> SafetyControlProfile:
    if persistent and persistent_store_factory is None:
        from runtime.safety.persistence import build_persistent_safety_stores
        def persistent_store_factory(threshold):
            return build_persistent_safety_stores(repetition_threshold=threshold)
    return _build_core_default_profile(
        *args,
        persistent=persistent,
        persistent_store_factory=persistent_store_factory,
        **kwargs,
    )
__all__ = [
    'CANON_RUNTIME_SAFETY_NAMESPACE',
    "ControlDecision",
    "ControlStatus",
    "RUNTIME_SAFETY_PUBLIC_API",
    "SAFETY_CONTROLS_CANON",
    "SafetyActionContext",
    "is_budget_free_text_message",
    "is_budget_free_read_projection",
    "free_budget_class",
    "is_routine_reply",
    "verified_inbound_reply_scope",
    "verified_native_inbound_coordinates",
    "verified_primary_telegram_actor",
    "telegram_action_fingerprint",
    "verified_telegram_idempotency_key",
    "SafetyKeyRegistry",
    "SimulationEvidenceVerifier",
    "safety_sqlite_path",
    "canonical_breaker_key",
    "canonical_action_id",
    "SafetyEvent",
    "PersistentSafetyStores",
    "SafetyControlProfile",
    "SafetyControlService",
    "build_default_profile",
    "is_safe_mode",
    "resolve_operational_safety_runtime",
]

CANON_RUNTIME_SAFETY_NAMESPACE = True
