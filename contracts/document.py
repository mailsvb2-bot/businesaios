from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_DOCUMENT_CONTRACT = True


class DocumentStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Document:
    """Stable business-document identity whose content lives in immutable Artifacts."""

    document_id: str
    tenant_id: str
    business_id: str
    artifact_id: str
    document_kind: str | None = None
    title: str | None = None
    revision: int = 1
    status: DocumentStatus = DocumentStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("document_id", "tenant_id", "business_id", "artifact_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "document_kind", _optional(self.document_kind, "document_kind", 100))
        object.__setattr__(self, "title", _optional(self.title, "title", 300))
        revision = int(self.revision)
        if revision < 1:
            raise ValueError("document revision must be >= 1")
        object.__setattr__(self, "revision", revision)
        object.__setattr__(self, "status", DocumentStatus(self.status))
        _validate_archived_lifecycle(self, "document", self.status)


class DocumentNotFound(LookupError):
    pass


__all__ = ["CANON_DOCUMENT_CONTRACT", "Document", "DocumentNotFound", "DocumentStatus"]
