from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

BUSINESS_RESOURCE_SCHEMA_VERSION = 1
CANON_BUSINESS_RESOURCE_CONTRACT = True


class ResourceLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class BusinessResource:
    """PII-free canonical operational Resource identity.

    A business Resource is deliberately narrower than technical runtime resources:
    it owns business identity/lifecycle only. Capacity, scheduling and allocation
    policies remain separate domain concerns.
    """

    resource_id: str
    tenant_id: str
    business_id: str
    resource_kind: str
    state_key: str | None = None
    asset_id: str | None = None
    schema_version: int = BUSINESS_RESOURCE_SCHEMA_VERSION
    lifecycle_status: ResourceLifecycleStatus = ResourceLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("resource_id", "tenant_id", "business_id", "resource_kind"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "state_key", _optional(self.state_key, "state_key", 160))
        object.__setattr__(self, "asset_id", _optional(self.asset_id, "asset_id", 200))
        if isinstance(self.schema_version, bool) or int(self.schema_version) != BUSINESS_RESOURCE_SCHEMA_VERSION:
            raise ValueError(f"unsupported business resource schema_version: {self.schema_version}")
        object.__setattr__(self, "schema_version", BUSINESS_RESOURCE_SCHEMA_VERSION)
        object.__setattr__(self, "lifecycle_status", ResourceLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "business resource", self.lifecycle_status)


class BusinessResourceNotFound(LookupError):
    pass


__all__ = [
    "BUSINESS_RESOURCE_SCHEMA_VERSION",
    "CANON_BUSINESS_RESOURCE_CONTRACT",
    "BusinessResource",
    "BusinessResourceNotFound",
    "ResourceLifecycleStatus",
]
