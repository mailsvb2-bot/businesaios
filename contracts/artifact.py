from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from contracts import _optional_text as _optional
from contracts import _required_text as _required
from contracts import _validate_archived_lifecycle

CANON_ARTIFACT_CONTRACT = True
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class ArtifactStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Artifact:
    """Canonical metadata identity for immutable business artifacts.

    Binary/content storage remains external. This entity stores only the scoped
    identity, an opaque storage reference, integrity metadata and lifecycle.
    """

    artifact_id: str
    tenant_id: str
    business_id: str
    artifact_kind: str | None = None
    storage_ref: str | None = None
    content_sha256: str | None = None
    media_type: str | None = None
    status: ArtifactStatus = ArtifactStatus.ACTIVE
    created_at_ms: int = 0
    updated_at_ms: int = 0
    archived_at_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("artifact_id", "tenant_id", "business_id"):
            object.__setattr__(self, field_name, _required(getattr(self, field_name), field_name))
        object.__setattr__(self, "artifact_kind", _optional(self.artifact_kind, "artifact_kind", 100))
        object.__setattr__(self, "storage_ref", _optional(self.storage_ref, "storage_ref", 500))
        object.__setattr__(self, "media_type", _optional(self.media_type, "media_type", 200))
        digest = _optional(self.content_sha256, "content_sha256", 64)
        if digest is not None and _SHA256_RE.fullmatch(digest) is None:
            raise ValueError("content_sha256 must be a 64-character hexadecimal digest")
        object.__setattr__(self, "content_sha256", None if digest is None else digest.lower())
        object.__setattr__(self, "status", ArtifactStatus(self.status))
        _validate_archived_lifecycle(self, "artifact", self.status)


class ArtifactNotFound(LookupError):
    pass


__all__ = ["Artifact", "ArtifactNotFound", "ArtifactStatus", "CANON_ARTIFACT_CONTRACT"]
