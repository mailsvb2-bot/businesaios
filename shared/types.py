from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from typing import Any


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def require_nonempty_text(value: object, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def new_id(prefix: str) -> str:
    normalized = prefix.strip().replace(' ', '_') or 'id'
    return f"{normalized}_{uuid.uuid4().hex[:12]}"


def ensure_jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return ensure_jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): ensure_jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [ensure_jsonable(item) for item in value]
    return value


def frozen_dict(mapping: Mapping[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if mapping:
        merged.update({str(key): ensure_jsonable(value) for key, value in mapping.items()})
    merged.update({str(key): ensure_jsonable(value) for key, value in extra.items()})
    return merged


@dataclass(frozen=True)
class Record:
    record_id: str = field(default_factory=lambda: new_id('rec'))
    created_at: datetime = field(default_factory=utc_now)

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return ensure_jsonable(payload)


# Legacy economic read normalization; no monetary or boundary validation.
def mapping_or_empty(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def text_or_empty(value: object) -> str:
    return str(value or "").strip()
