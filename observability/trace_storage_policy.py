from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from boot.bootstrap_config_surface import BootstrapConfigSurface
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


def trace_record_hash(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(serialize_trace_row(row=row).encode("utf-8")).hexdigest()


def read_trace_segment_strict(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append_trace_chain_row(path: Path, policy: TraceStoragePolicy, payload: dict[str, Any]) -> None:
    with advisory_file_lock(path, exclusive=True):
        rows = read_trace_segment_strict(path)
        if policy.backup_count > 0 and policy.should_rotate(
            path=path, current_record_count=len(rows), serialized_payload=serialize_trace_row(row=payload)
        ):
            rotate_trace_file(path=path, backup_count=policy.backup_count)
            rows = []
        payload["previous_hash"] = str(rows[-1].get("record_hash") or "GENESIS") if rows else "GENESIS"
        payload["record_hash"] = trace_record_hash(payload)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(serialize_trace_row(row=payload) + "\n")


def validate_trace_chain(path: Path, policy: TraceStoragePolicy, label: str) -> None:
    # Rotation and verification must observe the same set of segments.
    with advisory_file_lock(path, exclusive=False):
        for segment in trace_segment_paths(path=path, backup_count=policy.backup_count):
            previous_hash = "GENESIS"
            for row in read_trace_segment_strict(segment):
                if str(row.get("previous_hash") or "") != previous_hash:
                    raise ValueError(f"{label} trace chain previous_hash mismatch")
                expected = trace_record_hash({k: v for k, v in row.items() if k != "record_hash"})
                if str(row.get("record_hash") or "") != expected:
                    raise ValueError(f"{label} trace chain record_hash mismatch")
                previous_hash = expected


__all__ = [
    "CANON_TRACE_STORAGE_POLICY",
    "TraceStoragePolicy",
    "build_default_trace_storage_policy",
    "rotate_trace_file",
    "serialize_trace_row",
    "trace_segment_paths",
    "read_jsonl_segments",
]
