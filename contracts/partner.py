from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _required_text, _validate_archived_lifecycle

CANON_PARTNER_CONTRACT = True


class PartnerPartyKind(StrEnum):
    PERSON = "person"
    ORGANIZATION = "organization"


class PartnerStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Partner:
    """PII-minimal relationship to a canonical Person or Organization party."""

    partner_id: str
    tenant_id: str
    business_id: str
    party_kind: PartnerPartyKind
    party_id: str
    status: PartnerStatus = PartnerStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("partner_id", "tenant_id", "business_id", "party_id"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), field_name))
        object.__setattr__(self, "party_kind", PartnerPartyKind(self.party_kind))
        object.__setattr__(self, "status", PartnerStatus(self.status))
        _validate_archived_lifecycle(self, "partner", self.status)


class PartnerNotFound(LookupError):
    pass


__all__ = ["CANON_PARTNER_CONTRACT", "Partner", "PartnerNotFound", "PartnerPartyKind", "PartnerStatus"]
