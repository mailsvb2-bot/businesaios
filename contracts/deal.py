from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_DEAL_CONTRACT = True


class DealLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Deal:
    """PII-free canonical commercial deal lifecycle identity."""

    deal_id: str
    tenant_id: str
    business_id: str
    pipeline_key: str | None = None
    stage_key: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    lifecycle_status: DealLifecycleStatus = DealLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("deal_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "pipeline_key", _optional(self.pipeline_key, "pipeline_key", 120))
        object.__setattr__(self, "stage_key", _optional(self.stage_key, "stage_key", 120))
        if self.amount_minor is not None and (isinstance(self.amount_minor, bool) or not isinstance(self.amount_minor, int)):
            raise ValueError("amount_minor must be an integer minor-unit value")
        amount = self.amount_minor
        if amount is not None and amount < 0:
            raise ValueError("amount_minor cannot be negative")
        currency = _optional(self.currency, "currency", 16)
        if currency is not None:
            currency = currency.upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("currency must be a 3-letter code")
        if amount is not None and currency is None:
            raise ValueError("currency is required when amount_minor is set")
        object.__setattr__(self, "amount_minor", amount)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "lifecycle_status", DealLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "deal", self.lifecycle_status)


class DealNotFound(LookupError):
    pass


__all__ = ["CANON_DEAL_CONTRACT", "Deal", "DealLifecycleStatus", "DealNotFound"]
