"""Canonical storage-wiring owner for runtime boot.
This root surface is allowed to build storage adapters, but it must not become
an alternative runtime assembly path, registry surface, or decision owner.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runtime.platform.config.env_flags import env_path, env_str

CANON_RUNTIME_WIRING_OWNER = True
CANON_RUNTIME_WIRING_STORAGE_ONLY = True
CANON_RUNTIME_WIRING_NO_DECISION_LOGIC = True
CANON_RUNTIME_WIRING_NO_ROOT_REGISTRY = True
CANON_RUNTIME_WIRING_READINESS_SURFACE = True
CANON_RUNTIME_WIRING_ADMIN_VISIBLE = True
CANON_RUNTIME_WIRING_LIVE_SMOKE_SURFACE = True
_LEGACY_DB_ENGINE_ENV = "ME" + "TRO_DB_ENGINE"
DURABLE_STORE_ROLES = (
    "event_store",
    "ledger",
    "snapshot_store",
    "decision_archive",
    "outbox",
    "payment_outbox",
)
@dataclass(frozen=True)
class StorageConfig:
    env: str
    backend: str  # sqlite | postgres
    postgres_dsn: str | None
    postgres_event_store_enabled: bool = False
def _sqlite_path(env_name: str, *, base_dir: str, filename: str) -> str:
    return str(env_path(env_name, str(Path(base_dir) / filename)))
def resolve_storage_config() -> StorageConfig:
    env = (env_str("APP_ENV") or env_str("ENV", "dev")).strip().lower() or "dev"
    pg_dsn = (env_str("POSTGRES_DSN").strip() or env_str("DATABASE_URL").strip() or None)
    engine = (env_str("STORAGE_DB_ENGINE", env_str(_LEGACY_DB_ENGINE_ENV, "")).strip().lower() or "")
    backend_default = "postgres" if (pg_dsn or engine == "postgres") else "sqlite"
    backend = (env_str("STORAGE_BACKEND", backend_default) or backend_default).strip().lower()
    postgres_event_store_enabled = (
        str(env_str("BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE", "")).strip().lower()
        in {"1", "true", "yes", "on"}
    )
    if env == "prod":
        if backend != "postgres":
            raise RuntimeError(f"PROD_REQUIRES_POSTGRES_STORAGE_BACKEND:{backend}")
        if not pg_dsn:
            raise RuntimeError("PROD_REQUIRES_POSTGRES_DSN")
    return StorageConfig(
        env=env,
        backend=backend,
        postgres_dsn=pg_dsn,
        postgres_event_store_enabled=postgres_event_store_enabled,
    )
def describe_storage_readiness(storage: StorageConfig) -> dict[str, Any]:
    backend = str(storage.backend or "").strip().lower()
    env = str(storage.env or "").strip().lower() or "dev"
    has_postgres_dsn = bool(str(storage.postgres_dsn or "").strip())
    blockers: list[str] = []
    if env == "prod" and backend != "postgres":
        blockers.append(f"PROD_REQUIRES_POSTGRES_STORAGE_BACKEND:{backend}")
    if env == "prod" and not has_postgres_dsn:
        blockers.append("PROD_REQUIRES_POSTGRES_DSN")
    if backend == "postgres" and not has_postgres_dsn:
        blockers.append("POSTGRES_BACKEND_REQUIRES_DSN")
    return {
        "surface": "runtime.storage.wiring",
        "canonical_owner": "runtime.wiring",
        "storage_only": True,
        "decision_logic": False,
        "backend": backend,
        "env": env,
        "postgres_dsn_configured": has_postgres_dsn,
        "postgres_event_store_enabled": bool(getattr(storage, "postgres_event_store_enabled", False)),
        "roles": list(DURABLE_STORE_ROLES),
        "live_ready": not blockers,
        "blockers": blockers,
    }
def storage_control_plane_status(storage: StorageConfig) -> dict[str, Any]:
    readiness = describe_storage_readiness(storage)
    status = "ready" if bool(readiness["live_ready"]) else "blocked"
    return {
        "surface": "admin.control_plane.storage",
        "admin_visible": True,
        "status": status,
        "read_only": True,
        "side_effects": False,
        "live_smoke_checked": False,
        "canonical_owner": readiness["canonical_owner"],
        "backend": readiness["backend"],
        "env": readiness["env"],
        "roles": readiness["roles"],
        "blockers": readiness["blockers"],
        "readiness": readiness,
    }
def storage_live_smoke_status(storage: StorageConfig, *, base_dir: str = "data/runtime") -> dict[str, Any]:
    readiness = describe_storage_readiness(storage)
    result: dict[str, Any] = {
        "surface": "runtime.storage.live_smoke",
        "canonical_owner": "runtime.wiring",
        "read_only": False,
        "side_effects": True,
        "live_smoke_checked": True,
        "backend": readiness["backend"],
        "env": readiness["env"],
        "roles": list(DURABLE_STORE_ROLES),
        "role_status": {},
        "ok": False,
        "blockers": list(readiness["blockers"]),
    }
    if result["blockers"]:
        result["status"] = "blocked"
        return result
    try:
        with ExitStack() as stack:
            stores = build_durable_stores(stack, base_dir=base_dir, storage=storage)
            role_status: dict[str, bool] = {}
            for role, store in zip(DURABLE_STORE_ROLES, stores, strict=True):
                ping = getattr(store, "ping", None)
                role_status[role] = bool(ping()) if callable(ping) else False
            result["role_status"] = role_status
            result["ok"] = all(role_status.values())
            result["status"] = "passed" if result["ok"] else "failed"
            if not result["ok"]:
                result["blockers"].extend([f"ROLE_PING_FAILED:{role}" for role, ok in role_status.items() if not ok])
            return result
    except Exception as exc:
        result["status"] = "failed"
        result["error_type"] = type(exc).__name__
        result["error"] = str(exc)
        return result
def load_archived_decision(*, tenant_id: str, decision_id: str):
    storage = resolve_storage_config()
    if storage.backend == "postgres":
        if not storage.postgres_dsn:
            raise RuntimeError("POSTGRES_BACKEND_REQUIRES_DSN")
        from observability.platform.decision_archive.postgres_decision_archive import PostgresDecisionArchive
        with PostgresDecisionArchive(storage.postgres_dsn, tenant_id=tenant_id) as archive:
            return archive.get(str(decision_id))
    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive
    from runtime.tenancy.paths import TenantPaths
    configured = env_path("DATA_DIR", "")
    base = str(TenantPaths(tenant_id=str(tenant_id), base_root=configured.resolve() if str(configured) not in {".", ""} else (Path(__file__).resolve().parents[1] / "runtime" / "data").resolve()).data_root)
    with SqliteDecisionArchive(_sqlite_path("DECISIONS_SQLITE_PATH", base_dir=base, filename="decisions.db"), tenant_id=tenant_id) as archive:
        return archive.get(str(decision_id))

def build_event_store(stack: ExitStack, *, base_dir: str, storage: StorageConfig):
    """Open the canonical EventStore backend without constructing unrelated stores."""
    if storage.backend == "postgres":
        assert storage.postgres_dsn
        from runtime.platform.event_store.postgres_event_store import PostgresEventStore

        if not bool(getattr(storage, "postgres_event_store_enabled", False)):
            raise RuntimeError("POSTGRES_EVENT_STORE_REQUIRES_EXPLICIT_ENABLEMENT")
        return stack.enter_context(PostgresEventStore(storage.postgres_dsn, enabled=True))

    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    return stack.enter_context(
        SqliteEventStore(_sqlite_path("EVENTS_SQLITE_PATH", base_dir=base_dir, filename="events.db"))
    )


def build_snapshot_store(stack: ExitStack, *, base_dir: str, storage: StorageConfig):
    if storage.backend == "postgres":
        assert storage.postgres_dsn
        from observability.platform.snapshot_store.postgres_snapshot_store import PostgresSnapshotStore
        return stack.enter_context(PostgresSnapshotStore(storage.postgres_dsn))
    from observability.platform.snapshot_store.sqlite_snapshot_store import SqliteSnapshotStore
    return stack.enter_context(SqliteSnapshotStore(_sqlite_path("SNAPSHOT_SQLITE_PATH", base_dir=base_dir, filename="snapshots.db")))


def build_durable_stores(stack: ExitStack, *, base_dir: str, storage: StorageConfig, event_store=None):
    """Return (event_store, ledger, snapshot_store, decision_archive, outbox, payment_outbox)."""

    if event_store is None:
        event_store = build_event_store(stack, base_dir=base_dir, storage=storage)
    if storage.backend == "postgres":
        assert storage.postgres_dsn
        from observability.platform.decision_archive.postgres_decision_archive import PostgresDecisionArchive
        from runtime.platform.ledger.postgres_ledger import PostgresLedger
        from runtime.platform.outbox.postgres_outbox import PostgresOutbox
        from runtime.platform.outbox.postgres_payment_outbox import PostgresPaymentOutbox

        ledger = stack.enter_context(PostgresLedger(storage.postgres_dsn))
        snapshot_store = build_snapshot_store(stack, base_dir=base_dir, storage=storage)
        decision_archive = stack.enter_context(PostgresDecisionArchive(storage.postgres_dsn))
        outbox = stack.enter_context(PostgresOutbox(storage.postgres_dsn))
        payment_outbox = stack.enter_context(PostgresPaymentOutbox(storage.postgres_dsn))
        return event_store, ledger, snapshot_store, decision_archive, outbox, payment_outbox

    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive
    from runtime.platform.ledger.sqlite_ledger import SqliteLedger
    from runtime.platform.outbox.sqlite_outbox import SqliteOutbox
    from runtime.platform.outbox.sqlite_payment_outbox import SqlitePaymentOutbox

    ledger = stack.enter_context(SqliteLedger(_sqlite_path("LEDGER_SQLITE_PATH", base_dir=base_dir, filename="ledger.db")))
    snapshot_store = build_snapshot_store(stack, base_dir=base_dir, storage=storage)
    decision_archive = stack.enter_context(SqliteDecisionArchive(_sqlite_path("DECISIONS_SQLITE_PATH", base_dir=base_dir, filename="decisions.db")))
    outbox = stack.enter_context(SqliteOutbox(_sqlite_path("OUTBOX_SQLITE_PATH", base_dir=base_dir, filename="outbox.db")))
    payment_outbox = stack.enter_context(SqlitePaymentOutbox(_sqlite_path("PAYMENT_OUTBOX_SQLITE_PATH", base_dir=base_dir, filename="payment_outbox.db")))
    return event_store, ledger, snapshot_store, decision_archive, outbox, payment_outbox


def build_behavior_graph_store(stack: ExitStack, *, base_dir: str, storage: StorageConfig):
    if storage.backend == "postgres":
        assert storage.postgres_dsn
        from runtime.platform.behavior_graph.postgres_behavior_graph_store import PostgresBehaviorGraphStore

        return stack.enter_context(PostgresBehaviorGraphStore(storage.postgres_dsn))

    from runtime.platform.behavior_graph.sqlite_behavior_graph_store import SqliteBehaviorGraphStore

    return stack.enter_context(
        SqliteBehaviorGraphStore(_sqlite_path("BEHAVIOR_GRAPH_SQLITE_PATH", base_dir=base_dir, filename="behavior_graph.db"))
    )


__all__ = [
    "CANON_RUNTIME_WIRING_ADMIN_VISIBLE",
    "CANON_RUNTIME_WIRING_LIVE_SMOKE_SURFACE",
    "CANON_RUNTIME_WIRING_NO_DECISION_LOGIC",
    "CANON_RUNTIME_WIRING_NO_ROOT_REGISTRY",
    "CANON_RUNTIME_WIRING_OWNER",
    "CANON_RUNTIME_WIRING_READINESS_SURFACE",
    "CANON_RUNTIME_WIRING_STORAGE_ONLY",
    "DURABLE_STORE_ROLES",
    "StorageConfig",
    "build_behavior_graph_store",
    "build_durable_stores",
    "build_event_store",
    "load_archived_decision",
    "describe_storage_readiness",
    "resolve_storage_config",
    "storage_control_plane_status",
    "storage_live_smoke_status",
]
