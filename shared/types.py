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


def text_or_empty(value: object, *, default: str = "") -> str:
    return str(value or "").strip() or default



def first_nonempty_text(*values: object) -> str:
    return next((text for value in values if (text := text_or_empty(value))), "")


def legacy_sequence_list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list | tuple | set) else []


def legacy_storage_key(value: object, *, fallback: str) -> str:
    token = text_or_empty(value)
    if not token:
        return fallback
    return token.replace("\\", "_").replace("/", "_").replace(":", "_").replace(" ", "_")


def require_strict_text(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()

def require_mapping_value(name: str, value: Any) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return value

def nonnegative_legacy_int(value: object, *, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(0, int(parsed))


def datetime_json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unsupported json value: {type(value)!r}")


def finite_number(value: object) -> float | None:
    from math import isfinite
    if isinstance(value,bool): return None
    try: number=float(value)
    except (TypeError,ValueError): return None
    return number if isfinite(number) else None


def float_or_default(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def optional_normalized_text(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalized_text_list(value: object) -> list[str]:
    if isinstance(value, list | tuple | set):
        return [str(item).strip() for item in value if str(item).strip()]
    text = text_or_empty(value)
    return [text] if text else []
