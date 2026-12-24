from __future__ import annotations

import hashlib
import json
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

from boot.bootstrap_config_surface import BootstrapConfigSurface
from core.tenancy.normalization import require_tenant_id
from governance.persistence_codec import ensure_parent_dir, to_jsonable
from observability.storage_coordination import advisory_file_lock

CANON_COMPAT_SHIM = True
CANON_TRACE_STORAGE_POLICY = True


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class TraceStoragePolicy:
    max_records_per_segment: int = 10000
    max_bytes_per_segment: int = 5_000_000
    backup_count: int = 4

    def should_rotate(self, *, path: Path, current_record_count: int, serialized_payload: str) -> bool:
        if self.backup_count <= 0:
            return False
        if current_record_count >= self.max_records_per_segment:
            return True
        if not path.exists():
            return False
        try:
            current_size = path.stat().st_size
        except OSError:
            return False
        return current_size >= self.max_bytes_per_segment or len(serialized_payload.encode("utf-8")) >= self.max_bytes_per_segment


def build_default_trace_storage_policy(*, config_surface: BootstrapConfigSurface | None = None) -> TraceStoragePolicy:
    if config_surface is not None:
        return TraceStoragePolicy(
            max_records_per_segment=int(config_surface.trace_max_records),
            max_bytes_per_segment=int(config_surface.trace_max_bytes),
            backup_count=int(config_surface.trace_backup_count),
        )
    return TraceStoragePolicy(
        max_records_per_segment=_env_int("BUSINESAIOS_TRACE_MAX_RECORDS", 10000),
        max_bytes_per_segment=_env_int("BUSINESAIOS_TRACE_MAX_BYTES", 5_000_000),
        backup_count=_env_int("BUSINESAIOS_TRACE_BACKUP_COUNT", 4),
    )


def serialize_trace_row(*, row: Mapping[str, Any]) -> str:
    return json.dumps(dict(row), ensure_ascii=False, sort_keys=True)


def rotate_trace_file(*, path: Path, backup_count: int) -> None:
    if backup_count <= 0 or not path.exists():
        return
    oldest = path.with_suffix(path.suffix + f".{backup_count}")
    if oldest.exists():
        oldest.unlink()
    for idx in range(backup_count - 1, 0, -1):
        candidate = path.with_suffix(path.suffix + f".{idx}")
        if candidate.exists():
            candidate.replace(path.with_suffix(path.suffix + f".{idx + 1}"))
    path.replace(path.with_suffix(path.suffix + ".1"))


def trace_segment_paths(*, path: Path, backup_count: int) -> tuple[Path, ...]:
    candidates = [path.with_suffix(path.suffix + f".{idx}") for idx in range(backup_count, 0, -1)]
    candidates.append(path)
    return tuple(candidate for candidate in candidates if candidate.exists())


def read_jsonl_segments(*, path: Path, backup_count: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for candidate in trace_segment_paths(path=path, backup_count=backup_count):
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                rows.append(payload)
    return rows


class ValidatedTraceEvent(Protocol):
    def validate(self) -> None: ...


TraceEventT = TypeVar("TraceEventT", bound=ValidatedTraceEvent)


class TraceStorageCodec(ABC, Generic[TraceEventT]):
    """Shared storage encoding; event-specific decoding and ordering belong to the named trace adapter."""

    _trace_kind: str

    @staticmethod
    @abstractmethod
    def _deserialize(payload: dict[str, Any]) -> TraceEventT: ...

    @staticmethod
    def _canonical_payload(event: Any) -> dict[str, Any]:
        return {str(k): to_jsonable(v) for k, v in asdict(event).items()}

    @staticmethod
    def _record_hash(payload: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    @staticmethod
    def _trace_order(event: Any) -> Any:
        return event.emitted_at

    def _validate_rows(self, rows, *, persistent: bool) -> None:
        previous_hash = "GENESIS"
        for row in rows:
            previous = row.get("previous_hash")
            stored = row.get("record_hash")
            if persistent:
                previous, stored = str(previous or ""), str(stored or "")
            if previous != previous_hash:
                raise ValueError(f"{self._trace_kind} trace chain previous_hash mismatch")
            expected = self._record_hash({k: v for k, v in row.items() if k != "record_hash"})
            if stored != expected:
                raise ValueError(f"{self._trace_kind} trace chain record_hash mismatch")
            previous_hash = stored


class InMemoryTraceStorage(TraceStorageCodec[TraceEventT]):
    """In-memory trace chain used by the same typed trace adapters."""

    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []

    def append(self, event: TraceEventT) -> None:
        event.validate()
        payload = self._canonical_payload(event)
        payload["previous_hash"] = self._rows[-1]["record_hash"] if self._rows else "GENESIS"
        payload["record_hash"] = self._record_hash(payload)
        self._rows.append(payload)

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[TraceEventT, ...]:
        tid = require_tenant_id(tenant_id)
        items = [self._deserialize(row) for row in self._rows if row["tenant_id"] == tid and row["trace_id"] == trace_id]
        items.sort(key=self._trace_order)
        return tuple(items)

    def validate_chain(self) -> None:
        self._validate_rows(self._rows, persistent=False)


class PersistentTraceStorage(TraceStorageCodec[TraceEventT]):
    """Single append/rotate/read/validate implementation for all typed trace streams."""

    @staticmethod
    @abstractmethod
    def _default_path(*, config_surface: BootstrapConfigSurface | None = None) -> Path: ...

    def __init__(self, path: str | Path | None = None, *, storage_policy: TraceStoragePolicy | None = None,
                 config_surface: BootstrapConfigSurface | None = None) -> None:
        self._path = Path(path) if path is not None else self._default_path(config_surface=config_surface)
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

    def append(self, event: TraceEventT) -> None:
        event.validate()
        payload = self._canonical_payload(event)
        with advisory_file_lock(self._path, exclusive=True):
            current_segment_rows = self._read_current_segment()
            if self._storage_policy.should_rotate(
                path=self._path, current_record_count=len(current_segment_rows),
                serialized_payload=serialize_trace_row(row=payload),
            ):
                rotate_trace_file(path=self._path, backup_count=self._storage_policy.backup_count)
                current_segment_rows = []
                if not self._path.exists():
                    self._path.touch()
            payload["previous_hash"] = str(current_segment_rows[-1].get("record_hash") or "GENESIS") if current_segment_rows else "GENESIS"
            payload["record_hash"] = self._record_hash(payload)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
                fh.write("\n")

    def list_by_trace(self, *, tenant_id: str, trace_id: str) -> tuple[TraceEventT, ...]:
        tid = require_tenant_id(tenant_id)
        with advisory_file_lock(self._path, exclusive=False):
            rows = self._read_all_segments()
        items = [self._deserialize(row) for row in rows if row.get("tenant_id") == tid and row.get("trace_id") == trace_id]
        items.sort(key=self._trace_order)
        return tuple(items)

    def validate_chain(self) -> None:
        with advisory_file_lock(self._path, exclusive=False):
            segments = trace_segment_paths(path=self._path, backup_count=self._storage_policy.backup_count)
            for segment in segments:
                self._validate_rows(self._read_segment(segment), persistent=True)

    def _read_current_segment(self) -> list[dict[str, Any]]:
        return self._read_segment(self._path)

    def _read_all_segments(self) -> list[dict[str, Any]]:
        return read_jsonl_segments(path=self._path, backup_count=self._storage_policy.backup_count)

    def export_snapshot(self) -> dict[str, Any]:
        with advisory_file_lock(self._path, exclusive=False):
            segments = trace_segment_paths(path=self._path, backup_count=self._storage_policy.backup_count)
        return {"path": str(self._path), "segment_count": len(segments), "segments": tuple(str(item) for item in segments)}

    @staticmethod
    def _read_segment(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows


__all__ = [
    "CANON_TRACE_STORAGE_POLICY",
    "TraceStoragePolicy",
    "build_default_trace_storage_policy",
    "rotate_trace_file",
    "serialize_trace_row",
    "trace_segment_paths",
    "read_jsonl_segments",
]
