from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.tenancy.normalization import require_tenant_id
from observability.execution_trace_contract import DecisionTraceEvent
from observability.observability_store_paths import decision_trace_path
from observability.storage_coordination import advisory_file_lock
from observability.trace_storage_policy import InMemoryTraceStorage, PersistentTraceStorage

CANON_COMPAT_SHIM = True
CANON_DECISION_TRACE_STORE = True



def decision_trace_store_path(*, config_surface=None) -> Path:
    return decision_trace_path(config_surface=config_surface)


class NullDecisionTraceStore:
    def append(self, event: DecisionTraceEvent) -> None:
        event.validate()

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[DecisionTraceEvent, ...]:
        require_tenant_id(tenant_id)
        return ()

    def get(self, *, tenant_id: str, decision_id: str) -> DecisionTraceEvent | None:
        require_tenant_id(tenant_id)
        return None

    def validate_chain(self) -> None:
        return None


class _DecisionTraceEventCodec:
    _trace_kind = "decision"

    @staticmethod
    def _default_path(*, config_surface=None):
        return decision_trace_store_path(config_surface=config_surface)

    @staticmethod
    def _deserialize(payload: dict[str, Any]) -> DecisionTraceEvent:
        evidence_refs_raw = payload.get('evidence_refs') or ()
        if isinstance(evidence_refs_raw, list | tuple):
            evidence_refs = tuple(str(item) for item in evidence_refs_raw)
        else:
            evidence_refs = ()
        return DecisionTraceEvent(
            tenant_id=str(payload['tenant_id']),
            trace_id=str(payload['trace_id']),
            decision_id=str(payload['decision_id']),
            emitted_at=datetime.fromisoformat(str(payload['emitted_at'])),
            correlation_id=payload.get('correlation_id'),
            policy_id=payload.get('policy_id'),
            route_name=payload.get('route_name'),
            selected_action=payload.get('selected_action'),
            rationale_summary=payload.get('rationale_summary'),
            candidate_count=None if payload.get('candidate_count') is None else int(payload['candidate_count']),
            component=payload.get('component'),
            evidence_refs=evidence_refs,
            payload=dict(payload.get('payload', {})),
        )


class InMemoryDecisionTraceStore(_DecisionTraceEventCodec, InMemoryTraceStorage[DecisionTraceEvent]):
    def get(self, *, tenant_id: str, decision_id: str) -> DecisionTraceEvent | None:
        tid = require_tenant_id(tenant_id)
        needle = str(decision_id)
        for row in reversed(self._rows):
            if row['tenant_id'] == tid and str(row['decision_id']) == needle:
                return self._deserialize(row)
        return None


class PersistentDecisionTraceStore(_DecisionTraceEventCodec, PersistentTraceStorage[DecisionTraceEvent]):
    def get(self, *, tenant_id: str, decision_id: str) -> DecisionTraceEvent | None:
        tid = require_tenant_id(tenant_id)
        needle = str(decision_id)
        with advisory_file_lock(self._path, exclusive=False):
            rows = self._read_all_segments()
        for row in reversed(rows):
            if row.get('tenant_id') == tid and str(row.get('decision_id') or '') == needle:
                return self._deserialize(row)
        return None


__all__ = [
    'CANON_DECISION_TRACE_STORE',
    'InMemoryDecisionTraceStore',
    'NullDecisionTraceStore',
    'PersistentDecisionTraceStore',
    'decision_trace_store_path',
]
