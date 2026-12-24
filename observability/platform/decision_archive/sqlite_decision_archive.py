from __future__ import annotations

import json
from typing import Any

from observability.platform.decision_archive.envelope_codec import (
    _archive_scope,
    _materialize_archive_payload,
    _rebuild_envelope,
    _utc_now_iso,
)
from storage.sqlite_fallback import SqliteSessionFactory
from storage.tenant_partitioning import normalize_storage_tenant_id

CANON_SQLITE_DECISION_ARCHIVE = True


class SqliteDecisionArchive:
    """Dev deterministic replay archive with storage metadata hardening."""

    def __init__(self, path: str, *, tenant_id: str | None = None):
        self._path = str(path)
        self._tenant_id = normalize_storage_tenant_id(tenant_id)
        self._session_factory = SqliteSessionFactory(self._path, wal=True, busy_timeout_ms=5000, synchronous="NORMAL")
        self._session = None

    def __enter__(self):
        self._session = self._session_factory.open().__enter__()
        self._init_schema()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._session is not None:
            self._session.__exit__(exc_type, exc, tb)
            self._session = None

    @property
    def _db(self):
        if self._session is None:
            raise RuntimeError("sqlite decision archive is not open")
        return self._session

    def _init_schema(self) -> None:
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS decision_archive (
                decision_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                envelope_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                signature_kid TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_decision_archive_partition_key ON decision_archive(partition_key)")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_decision_archive_tenant_id ON decision_archive(tenant_id)")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_decision_archive_updated_at ON decision_archive(updated_at)")
        self._db.commit()

    def put(self, env: Any) -> None:
        payload = _materialize_archive_payload(env)
        env_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        now_iso = _utc_now_iso()
        immutable, tenant_id, partition_key = _archive_scope(env, self._tenant_id)
        conflict_clause = "ON CONFLICT(decision_id) DO NOTHING" if immutable else """
            ON CONFLICT(decision_id) DO UPDATE SET
                tenant_id=excluded.tenant_id,
                partition_key=excluded.partition_key,
                envelope_json=excluded.envelope_json,
                payload_sha256=excluded.payload_sha256,
                signature_kid=excluded.signature_kid,
                updated_at=excluded.updated_at
        """
        self._db.execute(
            f"""
            INSERT INTO decision_archive(
                decision_id,
                tenant_id,
                partition_key,
                envelope_json,
                payload_sha256,
                signature_kid,
                created_at,
                updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            {conflict_clause}
            """,
            (
                str(env.decision.decision_id),
                tenant_id,
                partition_key,
                env_json,
                str(payload.get("payload_hash") or ""),
                str(payload.get("kid") or ""),
                now_iso,
                now_iso,
            ),
        )
        self._db.commit()
        if immutable:
            stored = self.get(str(env.decision.decision_id))
            if stored is None or _materialize_archive_payload(stored) != payload:
                raise RuntimeError("AUTHENTICATED_DECISION_ARCHIVE_CONFLICT")


    def get(self, decision_id: str) -> Any | None:
        row = self._db.fetchone("SELECT envelope_json FROM decision_archive WHERE decision_id = ?", (str(decision_id),))
        if not row:
            return None
        env = _rebuild_envelope(json.loads(str(row[0] or "{}")))

        if (env.decision.policy_id == "authenticated-api-command@v1"
                and self._tenant_id not in {"global", env.decision.payload.get("tenant_id")}):
            return None
        return env

    def delete(self, decision_id: str) -> str:
        """Erase one archived decision; returns the id of its state snapshot ("" when there is none)."""
        row = self._db.fetchone("SELECT envelope_json FROM decision_archive WHERE decision_id=?", (str(decision_id),))
        if not row:
            return ""
        self._db.execute("DELETE FROM decision_archive WHERE decision_id=?", (str(decision_id),))
        self._db.commit()
        return str((json.loads(str(row[0] or "{}")).get("decision") or {}).get("snapshot_id") or "")

    def ping(self) -> bool:
        try:
            return self._db.fetchone("SELECT 1") is not None
        except Exception:
            return False
