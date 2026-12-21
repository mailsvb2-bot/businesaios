from __future__ import annotations

from typing import Any


class KindedPayloadBuilder:
    """Single payload-building primitive for thin web pages and components."""

    KIND: str = ''

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        kind = str(getattr(cls, 'KIND', '')).strip()
        if not kind:
            raise TypeError(f"{cls.__name__} must define non-empty KIND")

    def build(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {'kind': self.KIND, 'payload': dict(payload)}


def safe_int(value: Any, *, default: int = 0, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result
