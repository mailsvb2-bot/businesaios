from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_ORGANIZATION_CONTRACT = True


class OrganizationStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


def _timezone(value: object) -> str | None:
    text = _optional(value, "timezone_name", 120)
    if text is None:
        return None
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("invalid timezone_name") from exc
    return text


@dataclass(frozen=True, slots=True)
class Organization:
    organization_id: str
    tenant_id: str
    business_id: str
    name: str | None = None
    organization_type: str | None = None
    status: OrganizationStatus = OrganizationStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None
    timezone_name: str | None = None  # P5-3: the business timezone (IANA), canonical owner

    def __post_init__(self) -> None:
        for field_name in ("organization_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "name", _optional(self.name, "name", 300))
        object.__setattr__(self, "organization_type", _optional(self.organization_type, "organization_type", 100))
        object.__setattr__(self, "timezone_name", _timezone(self.timezone_name))
        object.__setattr__(self, "status", OrganizationStatus(self.status))
        _validate_archived_lifecycle(self, "organization", self.status)


class OrganizationNotFound(LookupError):
    pass


__all__ = [
    "CANON_ORGANIZATION_CONTRACT",
    "Organization",
    "OrganizationNotFound",
    "OrganizationStatus",
]
