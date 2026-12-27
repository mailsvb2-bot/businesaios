"""Canonical sqlite event store implementation.

Public API is unchanged; callers must keep importing
``runtime.platform.event_store.sqlite_event_store``.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from runtime.platform.event_store import sqlite_read_queries as _rq
from runtime.platform.event_store.sqlite_event_store_query_api import SqliteEventStoreQueryApi
from runtime.platform.event_store.sqlite_event_store_retention_api import SqliteEventStoreRetentionApi
from runtime.platform.event_store.sqlite_event_store_settings_api import SqliteEventStoreSettingsApi
from runtime.platform.event_store.sqlite_event_store_write_api import SqliteEventStoreWriteApi
from runtime.platform.event_store.sqlite_schema import backfill_legacy_tenant_ids, init_schema
from runtime.platform.outbox.sqlite_pragmas import configure_sqlite, is_prod_env
from shared.file_lock import process_file_lock

logger = logging.getLogger(__name__)


class SqliteEventStore(
    SqliteEventStoreWriteApi,
    SqliteEventStoreSettingsApi,
    SqliteEventStoreQueryApi,
    SqliteEventStoreRetentionApi,
):
    """Durable event store for dev/single-node."""

    @property
    def supports_durable_llm_budget(self) -> bool:
        return self._db is not None and self._path not in {"", ":memory:"}

    def __init__(self, path: str):
        self._path = str(path)
        self._db: sqlite3.Connection | None = None
        self._atomic_write_active = False

    def __enter__(self):
        # CPython gh-118172: concurrent callers must not reuse cached statements across threads.
        self._db = sqlite3.connect(self._path, timeout=5.0, check_same_thread=False, cached_statements=0)
        configure_sqlite(self._db, prod=is_prod_env())
        self._db.execute("PRAGMA journal_mode=WAL;")
        init_schema(self._db)
        backfill_legacy_tenant_ids(self._db)
        return self

    def __exit__(self, exc_type, exc, tb):
        db, self._db = self._db, None
        if db is not None:
            db.close()

    def ping(self) -> bool:
        try:
            assert self._db is not None
            self._db.execute("SELECT 1")
            return True
        except Exception:
            return False

    def serialized_effect(self, resource: str, *, shared: bool = False):
        if not self.supports_durable_llm_budget:
            raise RuntimeError("SQLITE_EFFECT_SCOPE_REQUIRES_DURABLE_STORE")
        path = Path(self._path).resolve()
        return process_file_lock(path.with_name(path.name + ".effect-" + sha256(resource.encode()).hexdigest() + ".lock"), shared=shared)

    @contextmanager
    def atomic_write(self):
        """One exclusive write transaction on a dedicated maintenance connection.

        Obtain the SQLite writer reservation before reading preconditions so
        another connection cannot change the approved snapshot before append.
        The existing append owner writes indexes and projections in this same
        transaction; interruption or any failed append rolls everything back.
        """
        db = self._db
        if db is None or self._atomic_write_active or db.in_transaction:
            raise RuntimeError("SQLITE_ATOMIC_WRITE_REQUIRES_IDLE_CONNECTION")
        db.execute("BEGIN IMMEDIATE")
        self._atomic_write_active = True
        try:
            yield
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            self._atomic_write_active = False

    def commit(self) -> None:
        assert self._db is not None
        if self._atomic_write_active:
            raise RuntimeError("SQLITE_ATOMIC_WRITE_EARLY_COMMIT")
        self._db.commit()

    def get_events_for_decision(
        self,
        *,
        tenant_id: str,
        decision_id: str,
        event_type: str,
    ) -> list[dict]:
        assert self._db is not None
        rows = self._db.execute(
            f"SELECT {_rq.EVENT_COLUMNS} FROM events "
            "WHERE tenant_id=? AND decision_id=? AND event_type=? "
            "ORDER BY timestamp_ms ASC, append_seq ASC",
            (str(tenant_id), str(decision_id), str(event_type)),
        ).fetchall()
        return [_rq._row_to_event(row) for row in rows]


__all__ = ["SqliteEventStore"]
