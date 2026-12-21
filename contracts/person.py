from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _required_text, _validate_archived_lifecycle

CANON_PERSON_CONTRACT = True


class PersonStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Person:
    """PII-minimal canonical human identity.

    Contact identifiers and names are intentionally not persisted here; those
    remain in dedicated privacy-aware surfaces such as Customer + SecretVault.
    """

    person_id: str
    tenant_id: str
    business_id: str
    status: PersonStatus = PersonStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("person_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), field_name))
        object.__setattr__(self, "status", PersonStatus(self.status))
        _validate_archived_lifecycle(self, "person", self.status)


class PersonNotFound(LookupError):
    pass


__all__ = ["CANON_PERSON_CONTRACT", "Person", "PersonNotFound", "PersonStatus"]
