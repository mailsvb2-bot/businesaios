from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

CANON_PLATFORM_SECURITY_SQLITE_STORES = True


def _ensure_parent(db_path: str) -> None:
    Path(str(db_path)).parent.mkdir(parents=True, exist_ok=True)


def open_security_sqlite_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _connect(db_path: str) -> Any:
    return open_security_sqlite_connection(str(db_path))


def require_aware(value: datetime, *, field_name: str) -> None:
    if value.tzinfo is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    require_aware(value, field_name="datetime")
    return value.isoformat()


def from_iso(value: str | None) -> datetime | None:
    if value in {None, ""}:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    require_aware(parsed, field_name="parsed datetime")
    return parsed


def normalize_scope_token(value: str | None) -> str:
    token = str(value or "").strip()
    return token if token else "-"


def denormalize_scope_token(value: str | None) -> str | None:
    token = str(value or "").strip()
    return None if token in {"", "-"} else token


class CredentialSqliteStore:
    """Durable credential/key store connection settings; domain tables stay separate."""

    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        self._path = Path(path)
        self._busy_timeout_ms = max(0, int(busy_timeout_ms))
        self._lock = threading.RLock()
        self._init_db()

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        _ensure_parent(str(self._path))
        conn = sqlite3.connect(str(self._path), timeout=max(1.0, self._busy_timeout_ms / 1000.0), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms};")
        return conn

    def _init_db(self) -> None:
        raise NotImplementedError


__all__ = [
    "CANON_PLATFORM_SECURITY_SQLITE_STORES",
    "_connect",
    "_ensure_parent",
    "open_security_sqlite_connection",
]
