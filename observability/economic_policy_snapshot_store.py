from __future__ import annotations

CANON_COMPAT_SHIM = True

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from observability.storage_coordination import append_strict_jsonl, iter_strict_jsonl
from shared.types import mapping_or_empty as _safe_dict

CANON_ECONOMIC_POLICY_SNAPSHOT_STORE = True


@dataclass(frozen=True, slots=True)
class EconomicPolicySnapshotRecord:
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.payload)


class EconomicPolicySnapshotStore(Protocol):
    @property
    def path(self) -> Path: ...

    def append(self, row: EconomicPolicySnapshotRecord) -> None: ...
    def append_payload(self, payload: Mapping[str, Any]) -> EconomicPolicySnapshotRecord: ...
    def list_rows(self) -> tuple[EconomicPolicySnapshotRecord, ...]: ...


class NoOpEconomicPolicySnapshotStore:
    def append(self, row: EconomicPolicySnapshotRecord) -> None:
        return None

    def append_payload(self, payload: Mapping[str, Any]) -> EconomicPolicySnapshotRecord:
        return EconomicPolicySnapshotRecord(payload=dict(payload))

    def list_rows(self) -> tuple[EconomicPolicySnapshotRecord, ...]:
        return ()


class InMemoryEconomicPolicySnapshotStore:
    def __init__(self) -> None:
        self._rows: dict[str, EconomicPolicySnapshotRecord] = {}
        self._order: list[str] = []

    def append(self, row: EconomicPolicySnapshotRecord) -> None:
        snapshot_id = str(row.payload.get('snapshot_id') or '')
        if snapshot_id and snapshot_id not in self._rows:
            self._order.append(snapshot_id)
        if snapshot_id:
            self._rows[snapshot_id] = row
        else:
            synthetic = str(len(self._order))
            self._order.append(synthetic)
            self._rows[synthetic] = row

    def append_payload(self, payload: Mapping[str, Any]) -> EconomicPolicySnapshotRecord:
        row = EconomicPolicySnapshotRecord(payload=dict(payload))
        self.append(row)
        return row

    def list_rows(self) -> tuple[EconomicPolicySnapshotRecord, ...]:
        return tuple(self._rows[key] for key in self._order if key in self._rows)


class JsonlEconomicPolicySnapshotStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def append(self, row: EconomicPolicySnapshotRecord) -> None:
        append_strict_jsonl(self._path, row.to_dict())

    def append_payload(self, payload: Mapping[str, Any]) -> EconomicPolicySnapshotRecord:
        row = EconomicPolicySnapshotRecord(payload=dict(payload))
        self.append(row)
        return row

    def list_rows(self) -> tuple[EconomicPolicySnapshotRecord, ...]:
        rows: list[EconomicPolicySnapshotRecord] = []
        for raw in iter_strict_jsonl(self._path):
            payload = _safe_dict(raw)
            rows.append(EconomicPolicySnapshotRecord(payload=payload))
        dedup: dict[str, EconomicPolicySnapshotRecord] = {}
        for row in rows:
            key = str(row.payload.get('snapshot_id') or '') or str(len(dedup))
            dedup[key] = row
        return tuple(dedup.values())


__all__ = [
    "CANON_ECONOMIC_POLICY_SNAPSHOT_STORE",
    "EconomicPolicySnapshotRecord",
    "EconomicPolicySnapshotStore",
    "NoOpEconomicPolicySnapshotStore",
    "InMemoryEconomicPolicySnapshotStore",
    "JsonlEconomicPolicySnapshotStore",
]
