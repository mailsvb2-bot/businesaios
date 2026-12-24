from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from core.tenancy.normalization import require_tenant_id
from observability.execution_trace_contract import ExecutionTraceEvent, TraceStage
from observability.observability_store_paths import execution_trace_path
from observability.storage_coordination import advisory_file_lock
from observability.trace_storage_policy import InMemoryTraceStorage, PersistentTraceStorage

CANON_COMPAT_SHIM = True
CANON_EXECUTION_TRACE_STORE = True



def execution_trace_store_path(*, config_surface=None) -> Path:
    return execution_trace_path(config_surface=config_surface)


class NullExecutionTraceStore:
    def append(self, event: ExecutionTraceEvent) -> None:
        event.validate()

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[ExecutionTraceEvent, ...]:
        require_tenant_id(tenant_id)
        return ()

    def list_by_run(self, *, tenant_id: str, run_id: str) -> tuple[ExecutionTraceEvent, ...]:
        require_tenant_id(tenant_id)
        return ()

    def validate_chain(self) -> None:
        return None


class _ExecutionTraceEventCodec:
    _trace_kind = "execution"

    @staticmethod
    def _default_path(*, config_surface=None):
        return execution_trace_store_path(config_surface=config_surface)

    @staticmethod
    def _trace_order(event):
        return event.sequence_no, event.emitted_at

    @staticmethod
    def _deserialize(payload: dict[str, Any]) -> ExecutionTraceEvent:
        return ExecutionTraceEvent(
            tenant_id=str(payload['tenant_id']),
            trace_id=str(payload['trace_id']),
            run_id=str(payload['run_id']),
            sequence_no=int(payload['sequence_no']),
            stage=TraceStage(str(payload['stage'])),
            event_type=str(payload['event_type']),
            emitted_at=datetime.fromisoformat(str(payload['emitted_at'])),
            correlation_id=payload.get('correlation_id'),
            decision_id=payload.get('decision_id'),
            action_id=payload.get('action_id'),
            executor_name=payload.get('executor_name'),
            component=payload.get('component'),
            payload=dict(payload.get('payload', {})),
        )


class InMemoryExecutionTraceStore(_ExecutionTraceEventCodec, InMemoryTraceStorage[ExecutionTraceEvent]):
    def list_by_run(self, *, tenant_id: str, run_id: str) -> tuple[ExecutionTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        items = [
            self._deserialize(row)
            for row in self._rows
            if row['tenant_id'] == tid and row['run_id'] == run_id
        ]
        items.sort(key=lambda x: (x.sequence_no, x.emitted_at))
        return tuple(items)


class PersistentExecutionTraceStore(_ExecutionTraceEventCodec, PersistentTraceStorage[ExecutionTraceEvent]):
    def list_by_run(self, *, tenant_id: str, run_id: str) -> tuple[ExecutionTraceEvent, ...]:
        tid = require_tenant_id(tenant_id)
        with advisory_file_lock(self._path, exclusive=False):
            rows = self._read_all_segments()
        items = [
            self._deserialize(row)
            for row in rows
            if row.get('tenant_id') == tid and row.get('run_id') == run_id
        ]
        items.sort(key=lambda x: (x.sequence_no, x.emitted_at))
        return tuple(items)


__all__ = [
    'CANON_EXECUTION_TRACE_STORE',
    'InMemoryExecutionTraceStore',
    'NullExecutionTraceStore',
    'PersistentExecutionTraceStore',
    'execution_trace_store_path',
]
