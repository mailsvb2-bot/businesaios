from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Barrier
from uuid import uuid4

from observability.platform.decision_archive.postgres_decision_archive import PostgresDecisionArchive
from observability.platform.snapshot_store.postgres_snapshot_store import PostgresSnapshotStore
from runtime.execution.crash_window_recovery_contract import ExecutionCrashWindowState, required_recovery_action
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.ledger.postgres_ledger import PostgresLedger
from runtime.platform.outbox.postgres_outbox import PostgresOutbox
from runtime.platform.outbox.postgres_payment_outbox import PostgresPaymentOutbox
from runtime.platform.postgres_contract import (
    REQUIRED_SCHEMA_OBJECTS,
    PostgresRuntimeProof,
    evaluate_postgres_contract,
)
from runtime.platform.postgres_migration_runner import apply_postgres_migrations
from runtime.platform.postgres_port import PostgresPort


@dataclass(frozen=True)
class PostgresLiveProbeConfig:
    dsn: str
    apply_migrations: bool = False
    tenant_id: str = "ci-postgres-live-tenant"
    proof_id: str = "ci-postgres-live-proof"
    backup_evidence_ok: bool = False


def _runtime_adapters_ready(dsn: str) -> bool:
    with ExitStack() as stack:
        adapters = (
            stack.enter_context(PostgresEventStore(dsn, enabled=True)),
            stack.enter_context(PostgresLedger(dsn)),
            stack.enter_context(PostgresSnapshotStore(dsn)),
            stack.enter_context(PostgresDecisionArchive(dsn)),
            stack.enter_context(PostgresOutbox(dsn)),
            stack.enter_context(PostgresPaymentOutbox(dsn)),
        )
        return all(bool(adapter.ping()) for adapter in adapters)


def _rows_to_names(rows: object) -> tuple[str, ...]:
    names: set[str] = set()
    for row in rows or []:  # type: ignore[assignment]
        try:
            names.add(str(row[0]))
        except Exception:
            continue
    return tuple(sorted(names))


def _schema_objects(port: PostgresPort) -> tuple[str, ...]:
    rows = port.fetchall(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = ANY(%s); ",
        (list(REQUIRED_SCHEMA_OBJECTS),),
    )
    return _rows_to_names(rows)


def _migrations(port: PostgresPort) -> tuple[str, ...]:
    try:
        rows = port.fetchall("SELECT migration_id FROM schema_migrations;")
        return _rows_to_names(rows)
    except Exception:
        port.rollback()
        return ()


def _event_store_roundtrip(dsn: str, *, tenant_id: str, proof_id: str) -> bool:
    event_id = f"pg-live-event-{proof_id}"
    with PostgresEventStore(dsn, enabled=True) as store:
        store.append_event(event_id=event_id, tenant_id=tenant_id, user_id="system",
                           source="postgres_live_probe", event_type="PostgresLiveProbeEvent", timestamp_ms=1,
                           decision_id=f"decision-{proof_id}", correlation_id=f"corr-{proof_id}",
                           payload={"proof_id": proof_id})
        return any(row["event_id"] == event_id and row["payload"].get("proof_id") == proof_id
                   for row in store.iter_events(tenant_id=tenant_id, event_type="PostgresLiveProbeEvent"))


def _parallel_pair(attempt, names):
    barrier = Barrier(len(names))

    def synchronized(name):
        barrier.wait(timeout=15)
        return attempt(name)

    with ThreadPoolExecutor(max_workers=len(names)) as executor:
        futures = [executor.submit(synchronized, name) for name in names]
        return [future.result(timeout=30) for future in futures]


def _insert_probe_outbox(port, *, outbox_id, tenant_id, idempotency_key, payload, concurrent=False):
    conflict = "idempotency_key" if concurrent else "outbox_id"
    port.execute(
        f"INSERT INTO runtime_outbox (outbox_id, tenant_id, idempotency_key, status, payload_json) "
        f"VALUES (%s,%s,%s,%s,%s) ON CONFLICT ({conflict}) DO NOTHING;",
        (outbox_id, tenant_id, idempotency_key, "pending", json.dumps(payload, sort_keys=True)),
    )


def _outbox_roundtrip(port: PostgresPort, *, tenant_id: str, proof_id: str) -> bool:
    outbox_id = f"pg-live-outbox-{proof_id}"
    idem = f"pg-live-idem-{proof_id}"
    _insert_probe_outbox(port, outbox_id=outbox_id, tenant_id=tenant_id,
                         idempotency_key=idem, payload={"proof_id": proof_id})
    port.execute(
        "UPDATE runtime_outbox "
        "SET status = 'claimed', claimed_at = NOW(), updated_at = NOW() "
        "WHERE outbox_id = %s AND status IN ('pending', 'claimed'); ",
        (outbox_id,),
    )
    port.execute(
        "UPDATE runtime_outbox "
        "SET status = 'verified', dispatched_at = COALESCE(dispatched_at, NOW()), verified_at = NOW(), updated_at = NOW() "
        "WHERE outbox_id = %s AND status = 'claimed'; ",
        (outbox_id,),
    )
    port.commit()
    row = port.fetchone("SELECT status FROM runtime_outbox WHERE outbox_id = %s;", (outbox_id,))
    return bool(row and row[0] == "verified")


def _outbox_concurrent_idempotency_roundtrip(
    port: PostgresPort,
    *,
    dsn: str,
    tenant_id: str,
    proof_id: str,
) -> bool:
    idempotency_key = f"pg-live-concurrent-idem-{proof_id}"
    outbox_ids = (
        f"pg-live-concurrent-a-{proof_id}",
        f"pg-live-concurrent-b-{proof_id}",
    )
    port.execute("DELETE FROM runtime_outbox WHERE idempotency_key = %s;", (idempotency_key,))
    port.commit()

    def _attempt_insert(outbox_id: str) -> None:
        with PostgresPort(dsn, application_name="businesaios-postgres-live-concurrency") as candidate:
            _insert_probe_outbox(candidate, outbox_id=outbox_id, tenant_id=tenant_id,
                                 idempotency_key=idempotency_key, concurrent=True,
                                 payload={"proof_id": proof_id, "candidate": outbox_id})
            candidate.commit()

    _parallel_pair(_attempt_insert, outbox_ids)
    row = port.fetchone(
        "SELECT COUNT(*), MIN(outbox_id) "
        "FROM runtime_outbox "
        "WHERE idempotency_key = %s; ",
        (idempotency_key,),
    )
    return bool(row and int(row[0]) == 1 and str(row[1]) in outbox_ids)


def _recovery_roundtrip(port: PostgresPort, *, tenant_id: str, proof_id: str) -> bool:
    ledger_id = f"pg-live-ledger-{proof_id}"
    recovery_id = f"pg-live-recovery-{proof_id}"
    action = required_recovery_action(
        ExecutionCrashWindowState(
            decision_id=f"decision-{proof_id}",
            idempotency_key=f"recovery-idem-{proof_id}",
            ledger_marked=True,
            dispatch_claimed=False,
            handler_dispatched=False,
            effect_verified=False,
        )
    ).value
    port.execute(
        "INSERT INTO execution_ledger (ledger_id, tenant_id, decision_id, idempotency_key, ledger_marked, dispatch_claimed, handler_dispatched, effect_verified) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (ledger_id) DO NOTHING; ",
        (ledger_id, tenant_id, f"decision-{proof_id}", f"recovery-idem-{proof_id}", True, False, False, False),
    )
    port.execute(
        "INSERT INTO recovery_queue (recovery_id, tenant_id, ledger_id, required_action, status, payload_json) "
        "VALUES (%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (recovery_id) DO NOTHING; ",
        (recovery_id, tenant_id, ledger_id, action, "pending", json.dumps({"proof_id": proof_id}, sort_keys=True)),
    )
    port.commit()
    row = port.fetchone("SELECT required_action, status FROM recovery_queue WHERE recovery_id = %s;", (recovery_id,))
    return bool(row and row[0] == "replay_dispatch" and row[1] == "pending")


def _rollback_roundtrip(port: PostgresPort, *, tenant_id: str, proof_id: str) -> bool:
    snapshot_id = f"pg-live-rollback-{proof_id}"
    port.execute(
        "DELETE FROM runtime_snapshots WHERE snapshot_id = %s;",
        (snapshot_id,),
    )
    port.commit()
    port.execute(
        "INSERT INTO runtime_snapshots (snapshot_id, tenant_id, snapshot_type, payload_json) "
        "VALUES (%s,%s,%s,%s); ",
        (snapshot_id, tenant_id, "rollback_probe", json.dumps({"proof_id": proof_id}, sort_keys=True)),
    )
    port.rollback()
    row = port.fetchone("SELECT snapshot_id FROM runtime_snapshots WHERE snapshot_id = %s;", (snapshot_id,))
    return row is None


def _ledger_chain_verification(port: PostgresPort, *, tenant_id: str, proof_id: str) -> bool:
    ledger_id = f"pg-live-chain-{proof_id}"
    idempotency_key = f"pg-live-chain-idem-{proof_id}"
    port.execute(
        "INSERT INTO execution_ledger (ledger_id, tenant_id, decision_id, idempotency_key, ledger_marked, dispatch_claimed, handler_dispatched, effect_verified) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (ledger_id) DO UPDATE SET "
        "ledger_marked = EXCLUDED.ledger_marked, "
        "dispatch_claimed = FALSE, "
        "handler_dispatched = FALSE, "
        "effect_verified = FALSE, "
        "updated_at = NOW(); ",
        (ledger_id, tenant_id, f"decision-chain-{proof_id}", idempotency_key, True, False, False, False),
    )
    port.execute("UPDATE execution_ledger SET dispatch_claimed = TRUE, updated_at = NOW() WHERE ledger_id = %s AND ledger_marked = TRUE;", (ledger_id,))
    port.execute("UPDATE execution_ledger SET handler_dispatched = TRUE, updated_at = NOW() WHERE ledger_id = %s AND dispatch_claimed = TRUE;", (ledger_id,))
    port.execute("UPDATE execution_ledger SET effect_verified = TRUE, updated_at = NOW() WHERE ledger_id = %s AND handler_dispatched = TRUE;", (ledger_id,))
    port.commit()
    row = port.fetchone(
        "SELECT ledger_marked, dispatch_claimed, handler_dispatched, effect_verified "
        "FROM execution_ledger WHERE ledger_id = %s AND tenant_id = %s; ",
        (ledger_id, tenant_id),
    )
    return bool(row and tuple(row) == (True, True, True, True))


def prove_xp_observation_transactions(dsn: str) -> dict[str, bool]:
    """Use isolated synthetic tenants; never touch existing business records."""
    token = uuid4().hex
    tenant = f"ci-xp-{token}"
    other = f"{tenant}-other"

    def fact(revision, name, previous=None):
        return {
            "step": "xp_event", "business_id": "proof-business", "connector_id": "proof-connector",
            "customer_ref": "proof-customer", "customer_id": "proof-customer",
            "receipt_id": f"receipt-{name}", "external_event_id": name,
            "payload_fingerprint": name,
            "observation": {"observation_key": "proof-signal", "revision": revision,
                            "supersedes_external_event_id": previous, "state": "active"},
        }

    def append(scope, payload, event_id):
        with PostgresEventStore(dsn, enabled=True) as store:
            store.append_event(event_id=f"{token}-{event_id}", tenant_id=scope,
                               user_id="system", source="postgres_live_probe",
                               event_type="business_admin@v1", timestamp_ms=1,
                               decision_id=f"proof-{token}", correlation_id=token, payload=payload)

    def rejected(scope, payload, event_id):
        try:
            append(scope, payload, event_id)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) in {"23505", "23514"}:
                return True
            raise
        return False

    initial = fact(1, "initial")
    append(tenant, initial, "initial")
    duplicate = rejected(tenant, initial, "duplicate")

    def contender(name):
        return rejected(tenant, fact(2, name, "initial"), name)

    fork = _parallel_pair(contender, ("left", "right")).count(True) == 1

    with PostgresEventStore(dsn, enabled=True) as reopened:
        rows = list(reopened.iter_events(tenant_id=tenant, event_type="business_admin@v1"))
    heads = [row["payload"] for row in rows if row["payload"]["observation"]["revision"] == 2]
    durable = len(rows) == 2 and len(heads) == 1
    append(tenant, {"step": "xp_feedback", "business_id": "proof-business",
                    "receipt_id": initial["receipt_id"], "feedback": "revoked"}, "revocation")
    revoked = durable and rejected(tenant, fact(3, "after-revocation", heads[0]["external_event_id"]),
                                    "after-revocation")
    append(other, initial, "other")
    with PostgresEventStore(dsn, enabled=True) as reopened:
        isolation = (reopened.count_events(tenant_id=other, event_type="business_admin@v1") == 1
                     and reopened.count_events(tenant_id=tenant, event_type="business_admin@v1") == 3)
    return {"duplicate_receipt_rejected": duplicate, "concurrent_fork_rejected": fork,
            "durable_head_reopened": durable, "revoked_lineage_rejected": revoked,
            "tenant_isolation": isolation}


def run_postgres_live_probe(config: PostgresLiveProbeConfig) -> dict[str, object]:
    if config.apply_migrations:
        apply_postgres_migrations(config.dsn)
    runtime_adapters_ok = _runtime_adapters_ready(config.dsn)
    with PostgresPort(config.dsn, application_name="businesaios-postgres-live") as port:
        live_ok = port.ping() and runtime_adapters_ok
        schema = _schema_objects(port)
        migrations = _migrations(port)
        event_ok = _event_store_roundtrip(config.dsn, tenant_id=config.tenant_id, proof_id=config.proof_id) if "events" in schema else False
        outbox_state_ok = _outbox_roundtrip(port, tenant_id=config.tenant_id, proof_id=config.proof_id) if "runtime_outbox" in schema else False
        outbox_concurrency_ok = "runtime_outbox" in schema and _outbox_concurrent_idempotency_roundtrip(
            port, dsn=config.dsn, tenant_id=config.tenant_id, proof_id=config.proof_id)
        recovery_ok = _recovery_roundtrip(port, tenant_id=config.tenant_id, proof_id=config.proof_id) if "recovery_queue" in schema else False
        rollback_ok = _rollback_roundtrip(port, tenant_id=config.tenant_id, proof_id=config.proof_id) if "runtime_snapshots" in schema else False
        ledger_chain_ok = _ledger_chain_verification(port, tenant_id=config.tenant_id, proof_id=config.proof_id) if "execution_ledger" in schema else False
    proof = PostgresRuntimeProof(
        database_url_present=True,
        postgres_enabled=True,
        psycopg_available=True,
        live_probe_ok=live_ok,
        schema_objects_present=schema,
        migrations_applied=migrations,
        event_store_roundtrip_ok=event_ok,
        outbox_roundtrip_ok=outbox_state_ok and outbox_concurrency_ok,
        recovery_contract_ok=recovery_ok,
        rollback_roundtrip_ok=rollback_ok,
        backup_evidence_ok=config.backup_evidence_ok,
        ledger_chain_verification_ok=ledger_chain_ok,
    )
    payload = evaluate_postgres_contract(proof)
    xp_proof = prove_xp_observation_transactions(config.dsn) if live_ok and "events" in schema else {}
    payload["xp_observation_transactions"] = xp_proof
    if not xp_proof or not all(xp_proof.values()):
        payload["status"] = "blocked"
        payload["violations"] = sorted(set(payload.get("violations") or ()) | {"postgres_xp_observation_proof_failed"})
    payload["runtime_adapters_ok"] = runtime_adapters_ok
    payload["outbox_state_transition_ok"] = outbox_state_ok
    payload["outbox_concurrent_idempotency_ok"] = outbox_concurrency_ok
    return payload


__all__ = ["PostgresLiveProbeConfig", "run_postgres_live_probe"]
