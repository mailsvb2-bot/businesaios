from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_OPPORTUNITY_CONTRACT = True


class OpportunityLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Opportunity:
    """PII-free canonical business opportunity lifecycle identity."""

    opportunity_id: str
    tenant_id: str
    business_id: str
    source_kind: str | None = None
    stage_key: str | None = None
    expected_value_minor: int | None = None
    currency: str | None = None
    lifecycle_status: OpportunityLifecycleStatus = OpportunityLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("opportunity_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "source_kind", _optional(self.source_kind, "source_kind", 120))
        object.__setattr__(self, "stage_key", _optional(self.stage_key, "stage_key", 120))
        value = self.expected_value_minor
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError("expected_value_minor must be an integer minor-unit value")
        if value is not None and value < 0:
            raise ValueError("expected_value_minor cannot be negative")
        currency = _optional(self.currency, "currency", 16)
        if currency is not None:
            currency = currency.upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("currency must be a 3-letter code")
        if value is not None and currency is None:
            raise ValueError("currency is required when expected_value_minor is set")
        object.__setattr__(self, "expected_value_minor", value)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "lifecycle_status", OpportunityLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "opportunity", self.lifecycle_status)


class OpportunityNotFound(LookupError):
    pass


__all__ = ["CANON_OPPORTUNITY_CONTRACT", "Opportunity", "OpportunityLifecycleStatus", "OpportunityNotFound"]
