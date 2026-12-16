from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_CAMPAIGN_CONTRACT = True


class CampaignLifecycleStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Campaign:
    """PII-free canonical business campaign lifecycle identity."""

    campaign_id: str
    tenant_id: str
    business_id: str
    channel_key: str | None = None
    objective_key: str | None = None
    budget_minor: int | None = None
    currency: str | None = None
    lifecycle_status: CampaignLifecycleStatus = CampaignLifecycleStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("campaign_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "channel_key", _optional(self.channel_key, "channel_key", 120))
        object.__setattr__(self, "objective_key", _optional(self.objective_key, "objective_key", 120))
        if self.budget_minor is not None and (isinstance(self.budget_minor, bool) or not isinstance(self.budget_minor, int)):
            raise ValueError("budget_minor must be an integer minor-unit value")
        budget = self.budget_minor
        if budget is not None and budget < 0:
            raise ValueError("budget_minor cannot be negative")
        currency = _optional(self.currency, "currency", 16)
        if currency is not None:
            currency = currency.upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValueError("currency must be a 3-letter code")
        if budget is not None and currency is None:
            raise ValueError("currency is required when budget_minor is set")
        object.__setattr__(self, "budget_minor", budget)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "lifecycle_status", CampaignLifecycleStatus(self.lifecycle_status))
        _validate_archived_lifecycle(self, "campaign", self.lifecycle_status)


class CampaignNotFound(LookupError):
    pass


__all__ = ["CANON_CAMPAIGN_CONTRACT", "Campaign", "CampaignLifecycleStatus", "CampaignNotFound"]
