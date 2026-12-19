from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_ASSET_CONTRACT = True
ASSET_SCHEMA_VERSION = 1


class AssetLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Asset:
    """PII-free canonical business asset identity and lifecycle."""

    asset_id: str
    tenant_id: str
    business_id: str
    asset_kind: str
    state_key: str | None = None
    book_value_minor: int | None = None
    currency: str | None = None
    schema_version: int = ASSET_SCHEMA_VERSION
    lifecycle_status: AssetLifecycleStatus = AssetLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("asset_id", "tenant_id", "business_id", "asset_kind"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "state_key", _optional(self.state_key, "state_key", 120))
        if isinstance(self.schema_version, bool) or int(self.schema_version) != ASSET_SCHEMA_VERSION:
            raise ValueError(f"unsupported asset schema_version: {self.schema_version}")
        object.__setattr__(self, "schema_version", ASSET_SCHEMA_VERSION)
        value = self.book_value_minor
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError("book_value_minor must be an integer minor-unit value")
        if value is not None and value < 0:
            raise ValueError("book_value_minor cannot be negative")
        currency = _optional(self.currency, "currency", 16)
        if currency is not None:
            currency = currency.upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("currency must be a 3-letter code")
        if value is not None and currency is None:
            raise ValueError("currency is required when book_value_minor is set")
        object.__setattr__(self, "book_value_minor", value)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "lifecycle_status", AssetLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "asset", self.lifecycle_status)


class AssetNotFound(LookupError):
    pass


__all__ = [
    "ASSET_SCHEMA_VERSION",
    "CANON_ASSET_CONTRACT",
    "Asset",
    "AssetLifecycleStatus",
    "AssetNotFound",
]
