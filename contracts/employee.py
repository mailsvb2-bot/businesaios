from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _required_text, _validate_archived_lifecycle

CANON_EMPLOYEE_CONTRACT = True


class EmployeeStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Employee:
    """PII-minimal employment relationship between Person and Organization."""

    employee_id: str
    tenant_id: str
    business_id: str
    person_id: str
    organization_id: str
    status: EmployeeStatus = EmployeeStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("employee_id", "tenant_id", "business_id", "person_id", "organization_id"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), field_name))
        object.__setattr__(self, "status", EmployeeStatus(self.status))
        _validate_archived_lifecycle(self, "employee", self.status)


class EmployeeNotFound(LookupError):
    pass


__all__ = ["CANON_EMPLOYEE_CONTRACT", "Employee", "EmployeeNotFound", "EmployeeStatus"]
