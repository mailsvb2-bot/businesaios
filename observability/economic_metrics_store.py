from __future__ import annotations

CANON_COMPAT_SHIM = True

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from observability.storage_coordination import append_strict_jsonl, iter_strict_jsonl
from shared.types import mapping_or_empty as _safe_dict
from shared.types import text_or_empty as _text

CANON_ECONOMIC_METRICS_STORE = True


@dataclass(frozen=True, slots=True)
class EconomicMetricsSnapshotRecord:
    snapshot_id: str
    counters: dict[str, float] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            'snapshot_id': self.snapshot_id,
            'counters': {str(k): float(v) for k, v in self.counters.items()},
            'metadata': dict(self.metadata),
        }


class EconomicMetricsStore(Protocol):
    def upsert(self, row: EconomicMetricsSnapshotRecord) -> EconomicMetricsSnapshotRecord: ...
    def upsert_payload(self, payload: Mapping[str, Any]) -> EconomicMetricsSnapshotRecord: ...
    def list_rows(self) -> tuple[EconomicMetricsSnapshotRecord, ...]: ...


def _snapshot_from_payload(payload: Mapping[str, Any]) -> EconomicMetricsSnapshotRecord:
    normalized = _safe_dict(payload)
    metadata = _safe_dict(normalized.get('metadata'))
    quality = _safe_dict(metadata.get('quality'))
    quality.setdefault('corrupted', False)
    quality.setdefault('quarantined', False)
    quality.setdefault('validation_reason', '')
    metadata['quality'] = quality
    return EconomicMetricsSnapshotRecord(
        snapshot_id=_text(normalized.get('snapshot_id') or 'economic-metrics'),
        counters={str(k): float(v) for k, v in _safe_dict(normalized.get('counters')).items()},
        metadata=metadata,
    )


class NoOpEconomicMetricsStore:
    def upsert(self, row: EconomicMetricsSnapshotRecord) -> EconomicMetricsSnapshotRecord:
        return row

    def upsert_payload(self, payload: Mapping[str, Any]) -> EconomicMetricsSnapshotRecord:
        return _snapshot_from_payload(payload)

    def list_rows(self) -> tuple[EconomicMetricsSnapshotRecord, ...]:
        return ()


class InMemoryEconomicMetricsStore:
    def __init__(self) -> None:
        self._rows: dict[str, EconomicMetricsSnapshotRecord] = {}

    def upsert(self, row: EconomicMetricsSnapshotRecord) -> EconomicMetricsSnapshotRecord:
        self._rows[row.snapshot_id] = row
        return row

    def upsert_payload(self, payload: Mapping[str, Any]) -> EconomicMetricsSnapshotRecord:
        return self.upsert(_snapshot_from_payload(payload))

    def list_rows(self) -> tuple[EconomicMetricsSnapshotRecord, ...]:
        return tuple(self._rows.values())


class JsonlEconomicMetricsStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def upsert(self, row: EconomicMetricsSnapshotRecord) -> EconomicMetricsSnapshotRecord:
        append_strict_jsonl(self._path, row.to_dict())
        return row

    def upsert_payload(self, payload: Mapping[str, Any]) -> EconomicMetricsSnapshotRecord:
        return self.upsert(_snapshot_from_payload(payload))

    def list_rows(self) -> tuple[EconomicMetricsSnapshotRecord, ...]:
        rows: list[EconomicMetricsSnapshotRecord] = []
        for raw in iter_strict_jsonl(self._path):
            payload = _safe_dict(raw)
            rows.append(EconomicMetricsSnapshotRecord(
                snapshot_id=_text(payload.get('snapshot_id') or 'economic-metrics'),
                counters={str(k): float(v) for k, v in _safe_dict(payload.get('counters')).items()},
                metadata=_safe_dict(payload.get('metadata')),
            ))
        return tuple({row.snapshot_id: row for row in rows}.values())


__all__ = [
    'CANON_ECONOMIC_METRICS_STORE',
    'EconomicMetricsSnapshotRecord',
    'EconomicMetricsStore',
    'NoOpEconomicMetricsStore',
    'InMemoryEconomicMetricsStore',
    'JsonlEconomicMetricsStore',
]
