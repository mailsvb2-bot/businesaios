"""Canonical shared domain contracts surface."""

CANON_CONTRACT_NAMESPACE = True


def _required_text(value: object, field_name: str, limit: int = 200) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit or any(ord(ch) < 32 for ch in text):
        raise ValueError(f"invalid {field_name}")
    return text


def _optional_text(value: object, field_name: str, limit: int = 200) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).replace("\x00", " ").split()).strip()
    if not text:
        return None
    if len(text) > limit or any(ord(ch) < 32 for ch in text):
        raise ValueError(f"invalid {field_name}")
    return text


def _validate_archived_lifecycle(entity, kind: str, status: str, *, status_label: str | None = None) -> None:
    """Apply the shared active/archived invariant to an immutable domain entity."""
    created, updated = int(entity.created_at_ms), int(entity.updated_at_ms)
    if created < 0 or updated < created:
        raise ValueError(f"{kind} timestamps are invalid")
    object.__setattr__(entity, "created_at_ms", created)
    object.__setattr__(entity, "updated_at_ms", updated)
    if entity.archived_at_ms is not None:
        archived = int(entity.archived_at_ms)
        if archived < created:
            raise ValueError("archived_at_ms must be >= created_at_ms")
        object.__setattr__(entity, "archived_at_ms", archived)
    label = status_label or kind
    if status == "archived" and entity.archived_at_ms is None:
        raise ValueError(f"archived {label} requires archived_at_ms")
    if status == "active" and entity.archived_at_ms is not None:
        raise ValueError(f"active {label} cannot have archived_at_ms")
