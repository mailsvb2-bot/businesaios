"""Live XP transaction proof through the canonical PostgreSQL EventStore."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from runtime.platform.event_store.postgres_event_store import PostgresEventStore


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
    barrier = Barrier(2)

    def contender(name):
        barrier.wait(timeout=15)
        return rejected(tenant, fact(2, name, "initial"), name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [pool.submit(contender, name) for name in ("left", "right")]
        fork = [a.result(timeout=30), b.result(timeout=30)].count(True) == 1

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
