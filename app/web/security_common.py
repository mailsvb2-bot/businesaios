from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from shared.types import utc_now as utc_now


def to_aware_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def string_or_none(value: Any) -> str | None:
    text = str(value or '').strip()
    return text or None
