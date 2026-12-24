from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.tenancy.normalization import require_tenant_id
from observability.execution_trace_contract import EffectDisposition, RuntimeEffectTraceEvent
from observability.observability_store_paths import runtime_effect_trace_path
from observability.trace_storage_policy import InMemoryTraceStorage, PersistentTraceStorage

CANON_COMPAT_SHIM = True
CANON_RUNTIME_EFFECT_TRACE_STORE = True



def runtime_effect_trace_store_path(*, config_surface=None) -> Path:
    return runtime_effect_trace_path(config_surface=config_surface)


class NullRuntimeEffectTraceStore:
    def append(self, event: RuntimeEffectTraceEvent) -> None:
        event.validate()

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[RuntimeEffectTraceEvent, ...]:
        require_tenant_id(tenant_id)
        return ()

    def list_by_effect_type(self, *, tenant_id: str, effect_type: str, limit: int = 200) -> tuple[RuntimeEffectTraceEvent, ...]:
        require_tenant_id(tenant_id)
        return ()

    def validate_chain(self) -> None:
        return None


class _RuntimeEffectTraceEventCodec:
    _trace_kind = "runtime effect"

    @staticmethod
    def _default_path(*, config_surface=None):
        return runtime_effect_trace_store_path(config_surface=config_surface)

    @staticmethod
    def _deserialize(payload: dict[str, Any]) -> RuntimeEffectTraceEvent:
        return RuntimeEffectTraceEvent(
            tenant_id=str(payload['tenant_id']),
            trace_id=str(payload['trace_id']),
            effect_id=str(payload['effect_id']),
            effect_type=str(payload['effect_type']),
            disposition=EffectDisposition(str(payload['disposition'])),
            emitted_at=datetime.fromisoformat(str(payload['emitted_at'])),
            correlation_id=payload.get('correlation_id'),
            decision_id=payload.get('decision_id'),
            action_id=payload.get('action_id'),
            connector_name=payload.get('connector_name'),
            external_reference=payload.get('external_reference'),
            idempotency_key=payload.get('idempotency_key'),
            verification_reference=payload.get('verification_reference'),
            component=payload.get('component'),
            payload=dict(payload.get('payload', {})),
        )


class InMemoryRuntimeEffectTraceStore(_RuntimeEffectTraceEventCodec, InMemoryTraceStorage[RuntimeEffectTraceEvent]):
    def list_by_effect_type(self, *, tenant_id: str, effect_type: str, limit: int = 200) -> tuple[RuntimeEffectTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        items = [
            self._deserialize(row)
            for row in reversed(self._rows)
            if row['tenant_id'] == tid and row['effect_type'] == effect_type
        ]
        return tuple(items[: max(0, int(limit))])


class PersistentRuntimeEffectTraceStore(_RuntimeEffectTraceEventCodec, PersistentTraceStorage[RuntimeEffectTraceEvent]):
    def list_by_effect_type(self, *, tenant_id: str, effect_type: str, limit: int = 200) -> tuple[RuntimeEffectTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        items = [
            self._deserialize(row)
            for row in reversed(self._read_all_segments())
            if row.get('tenant_id') == tid and row.get('effect_type') == effect_type
        ]
        return tuple(items[: max(0, int(limit))])


__all__ = [
    'CANON_RUNTIME_EFFECT_TRACE_STORE',
    'InMemoryRuntimeEffectTraceStore',
    'NullRuntimeEffectTraceStore',
    'PersistentRuntimeEffectTraceStore',
    'runtime_effect_trace_store_path',
]
