from __future__ import annotations

import json
from typing import Any

from observability.platform.decision_archive.envelope_codec import (
    _archive_scope,
    _materialize_archive_payload,
    _rebuild_envelope,
    _utc_now_iso,
)
from storage.postgres_session import PostgresSessionFactory
from storage.tenant_partitioning import normalize_storage_tenant_id

CANON_POSTGRES_DECISION_ARCHIVE = True


class PostgresDecisionArchive:
    def __init__(self, dsn: str, *, tenant_id: str | None = None):
        self._dsn = str(dsn)
        self._tenant_id = normalize_storage_tenant_id(tenant_id)
        self._session_factory = PostgresSessionFactory(
            self._dsn,
            application_name="businesaios-archive",
            statement_timeout_ms=30000,
            lock_timeout_ms=5000,
        )
        self._session = None
        self._legacy_payload_column = False

    def __enter__(self) -> PostgresDecisionArchive:
        self._session = self._session_factory.open().__enter__()
        self._verify_schema()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._session is not None:
            self._session.__exit__(exc_type, exc, tb)
            self._session = None

    @property
    def _db(self):
        if self._session is None:
            raise RuntimeError("postgres decision archive is not open")
        return self._session

    def _verify_schema(self) -> None:
        row = self._db.fetchone(
            """
            SELECT
              EXISTS (SELECT 1 FROM schema_migrations WHERE migration_id = 'decision_archive_v2') AS migrated,
              EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'decision_archive'
                  AND column_name = 'envelope_json'
              ) AS envelope_ready,
              EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'decision_archive'
                  AND column_name = 'payload_json'
              ) AS legacy_payload_ready;
            """
        )
        self._db.commit()
        if not row or not bool(row.get("migrated")) or not bool(row.get("envelope_ready")):
            raise RuntimeError("POSTGRES_DECISION_ARCHIVE_SCHEMA_MIGRATION_REQUIRED")
        self._legacy_payload_column = bool(row.get("legacy_payload_ready"))

    def put(self, env: Any) -> None:
        payload = _materialize_archive_payload(env)
        env_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        now_iso = _utc_now_iso()
        immutable, tenant_id, partition_key = _archive_scope(env, self._tenant_id)
        conflict_clause = "ON CONFLICT (decision_id) DO NOTHING" if immutable else """
            ON CONFLICT (decision_id) DO UPDATE SET
                tenant_id=EXCLUDED.tenant_id,
                partition_key=EXCLUDED.partition_key,
                envelope_json=EXCLUDED.envelope_json,
                payload_sha256=EXCLUDED.payload_sha256,
                signature_kid=EXCLUDED.signature_kid,
                updated_at=EXCLUDED.updated_at;
        """
        # v2 migrations preserve legacy payload_json NOT NULL. New rows must satisfy
        # both formats without rewriting legacy archived bytes.
        legacy_column = ", payload_json" if self._legacy_payload_column else ""
        legacy_placeholder = ", %s" if self._legacy_payload_column else ""
        legacy_value = (env_json,) if self._legacy_payload_column else ()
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
                updated_at{legacy_column}
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s{legacy_placeholder})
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
                *legacy_value,
            ),
        )
        self._db.commit()
        if immutable:
            stored = self.get(str(env.decision.decision_id))
            if stored is None or _materialize_archive_payload(stored) != payload:
                raise RuntimeError("AUTHENTICATED_DECISION_ARCHIVE_CONFLICT")


    def get(self, decision_id: str) -> Any | None:
        row = self._db.fetchone(
            "SELECT envelope_json FROM decision_archive WHERE decision_id=%s LIMIT 1;",
            (str(decision_id),),
        )
        if not row:
            return None
        env = _rebuild_envelope(json.loads(str(row.get("envelope_json") or "{}")))

        if (env.decision.policy_id == "authenticated-api-command@v1"
                and self._tenant_id not in {"global", env.decision.payload.get("tenant_id")}):
            return None
        return env

    def delete(self, decision_id: str) -> str:
        """Erase one archived decision; returns the id of its state snapshot ("" when there is none)."""
        row = self._db.fetchone("SELECT envelope_json FROM decision_archive WHERE decision_id=%s", (str(decision_id),))
        if not row:
            return ""
        self._db.execute("DELETE FROM decision_archive WHERE decision_id=%s", (str(decision_id),))
        self._db.commit()
        return str((json.loads(str(row.get("envelope_json") or "{}")).get("decision") or {}).get("snapshot_id") or "")

    def ping(self) -> bool:
        try:
            return self._db.fetchone("SELECT 1 AS ok;") is not None
        except Exception:
            return False
