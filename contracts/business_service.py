from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_BUSINESS_SERVICE_CONTRACT = True


class BusinessServiceStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class BusinessService:
    """Canonical business service entity, distinct from runtime/application services."""

    service_id: str
    tenant_id: str
    business_id: str
    name: str | None = None
    category: str | None = None
    status: BusinessServiceStatus = BusinessServiceStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("service_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "name", _optional(self.name, "name", 300))
        object.__setattr__(self, "category", _optional(self.category, "category", 100))
        object.__setattr__(self, "status", BusinessServiceStatus(self.status))
        _validate_archived_lifecycle(self, "business service", self.status)


class BusinessServiceNotFound(LookupError):
    pass


__all__ = ["BusinessService", "BusinessServiceNotFound", "BusinessServiceStatus", "CANON_BUSINESS_SERVICE_CONTRACT"]
