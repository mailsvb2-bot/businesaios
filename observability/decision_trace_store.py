from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from boot.bootstrap_config_surface import BootstrapConfigSurface
from core.tenancy.normalization import require_tenant_id
from governance.persistence_codec import ensure_parent_dir, to_jsonable
from observability.execution_trace_contract import DecisionTraceEvent
from observability.observability_store_paths import decision_trace_path
from observability.storage_coordination import advisory_file_lock
from observability.trace_storage_policy import (
    TraceStoragePolicy,
    append_trace_chain_row,
    build_default_trace_storage_policy,
    read_jsonl_segments,
    read_trace_segment_strict,
    trace_record_hash,
    trace_segment_paths,
    validate_trace_chain,
)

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


class InMemoryDecisionTraceStore:
    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []

    def append(self, event: DecisionTraceEvent) -> None:
        event.validate()
        payload = self._canonical_payload(event)
        payload['previous_hash'] = self._rows[-1]['record_hash'] if self._rows else 'GENESIS'
        payload['record_hash'] = self._record_hash(payload)
        self._rows.append(payload)

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[DecisionTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        items = [
            self._deserialize(row)
            for row in self._rows
            if row['tenant_id'] == tid and row['trace_id'] == trace_id
        ]
        items.sort(key=lambda x: x.emitted_at)
        return tuple(items)

    def get(self, *, tenant_id: str, decision_id: str) -> DecisionTraceEvent | None:
        tid = require_tenant_id(tenant_id)
        needle = str(decision_id)
        for row in reversed(self._rows):
            if row['tenant_id'] == tid and str(row['decision_id']) == needle:
                return self._deserialize(row)
        return None

    def validate_chain(self) -> None:
        previous_hash = 'GENESIS'
        for row in self._rows:
            if row.get('previous_hash') != previous_hash:
                raise ValueError('decision trace chain previous_hash mismatch')
            expected_hash = self._record_hash({k: v for k, v in row.items() if k != 'record_hash'})
            if row.get('record_hash') != expected_hash:
                raise ValueError('decision trace chain record_hash mismatch')
            previous_hash = expected_hash

    @staticmethod
    def _canonical_payload(event: DecisionTraceEvent) -> dict[str, Any]:
        return {str(k): to_jsonable(v) for k, v in asdict(event).items()}

    _record_hash = staticmethod(trace_record_hash)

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


class PersistentDecisionTraceStore:
    def __init__(self, path: str | Path | None = None, *, storage_policy: TraceStoragePolicy | None = None, config_surface: BootstrapConfigSurface | None = None) -> None:
        self._path = Path(path) if path is not None else decision_trace_store_path(config_surface=config_surface)
        self._storage_policy = storage_policy or build_default_trace_storage_policy(config_surface=config_surface)
        ensure_parent_dir(self._path)
        if not self._path.exists():
            self._path.touch()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def storage_policy(self) -> TraceStoragePolicy:
        return self._storage_policy

    def append(self, event: DecisionTraceEvent) -> None:
        event.validate()
        payload = self._canonical_payload(event)
        append_trace_chain_row(self._path, self._storage_policy, payload)

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[DecisionTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        with advisory_file_lock(self._path, exclusive=False):
            rows = self._read_all_segments()
        items = [
            self._deserialize(row)
            for row in rows
            if row.get('tenant_id') == tid and row.get('trace_id') == trace_id
        ]
        items.sort(key=lambda x: x.emitted_at)
        return tuple(items)

    def get(self, *, tenant_id: str, decision_id: str) -> DecisionTraceEvent | None:
        tid = require_tenant_id(tenant_id)
        needle = str(decision_id)
        with advisory_file_lock(self._path, exclusive=False):
            rows = self._read_all_segments()
        for row in reversed(rows):
            if row.get('tenant_id') == tid and str(row.get('decision_id') or '') == needle:
                return self._deserialize(row)
        return None

    def validate_chain(self) -> None:
        validate_trace_chain(self._path, self._storage_policy, 'decision')

    def _read_current_segment(self) -> list[dict[str, Any]]:
        return self._read_segment(self._path)

    def _read_all_segments(self) -> list[dict[str, Any]]:
        return read_jsonl_segments(path=self._path, backup_count=self._storage_policy.backup_count)

    def export_snapshot(self) -> dict[str, Any]:
        with advisory_file_lock(self._path, exclusive=False):
            segments = trace_segment_paths(path=self._path, backup_count=self._storage_policy.backup_count)
        return {
            "path": str(self._path),
            "segment_count": len(segments),
            "segments": tuple(str(item) for item in segments),
        }

    _read_segment = staticmethod(read_trace_segment_strict)

    @staticmethod
    def _canonical_payload(event: DecisionTraceEvent) -> dict[str, Any]:
        return {str(k): to_jsonable(v) for k, v in asdict(event).items()}

    _record_hash = staticmethod(trace_record_hash)

    _deserialize = staticmethod(InMemoryDecisionTraceStore._deserialize)


__all__ = [
    'CANON_DECISION_TRACE_STORE',
    'InMemoryDecisionTraceStore',
    'NullDecisionTraceStore',
    'PersistentDecisionTraceStore',
    'decision_trace_store_path',
]
