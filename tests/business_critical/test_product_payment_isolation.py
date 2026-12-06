from __future__ import annotations

from collections.abc import Iterable

import pytest

from core.payments.read_model import latest_payment_status
from core.read_model.cache import global_cache


class FakeEventStore:
    def __init__(self, events: list[dict]) -> None:
        self.events = list(events)

    def iter_events(
        self,
        *,
        tenant_id: str,
        start_ms: int = 0,
        end_ms: int | None = None,
        event_type: str | None = None,
        user_id: str | None = None,
        **_kwargs,
    ) -> Iterable[dict]:
        return [
            event
            for event in self.events
            if event["tenant_id"] == tenant_id
            and (user_id is None or event["user_id"] == user_id)
            and (event_type is None or event["event_type"] == event_type)
            and int(event.get("timestamp_ms") or 0) >= int(start_ms or 0)
            and (end_ms is None or int(event.get("timestamp_ms") or 0) < int(end_ms))
        ]


def _payment_event(*, event_type: str, product_id: str, status: str, timestamp_ms: int) -> dict:
    return {
        "tenant_id": "business-a",
        "user_id": "user-1",
        "event_type": event_type,
        "timestamp_ms": timestamp_ms,
        "payload": {
            "external_id": f"payment-{product_id}",
            "status": status,
            "metadata": {
                "tenant_id": "business-a",
                "product_id": product_id,
                "order_id": f"order-{product_id}",
            },
        },
    }


@pytest.fixture(autouse=True)
def _clear_cache():
    global_cache().clear()
    yield
    global_cache().clear()


@pytest.mark.lock
def test_payment_for_one_product_does_not_mark_another_product_as_paid() -> None:
    store = FakeEventStore(
        [
            _payment_event(
                event_type="payment_captured",
                product_id="crm-pro",
                status="succeeded",
                timestamp_ms=100,
            ),
            _payment_event(
                event_type="payment_failed",
                product_id="hr-pro",
                status="failed",
                timestamp_ms=200,
            ),
        ]
    )

    crm = latest_payment_status(
        event_store=store,
        tenant_id="business-a",
        product_id="crm-pro",
        user_id="user-1",
    )
    hr = latest_payment_status(
        event_store=store,
        tenant_id="business-a",
        product_id="hr-pro",
        user_id="user-1",
    )

    assert crm["status"] == "succeeded"
    assert crm["product_id"] == "crm-pro"
    assert hr["status"] == "failed"
    assert hr["product_id"] == "hr-pro"


@pytest.mark.lock
def test_payment_cache_key_includes_product_scope() -> None:
    store = FakeEventStore(
        [
            _payment_event(
                event_type="payment_captured",
                product_id="crm-pro",
                status="succeeded",
                timestamp_ms=100,
            )
        ]
    )

    assert latest_payment_status(
        event_store=store,
        tenant_id="business-a",
        product_id="crm-pro",
        user_id="user-1",
    )["status"] == "succeeded"
    assert latest_payment_status(
        event_store=store,
        tenant_id="business-a",
        product_id="hr-pro",
        user_id="user-1",
    ) == {"status": "none", "product_id": "hr-pro"}


def test_payment_projection_reads_only_payment_events():
    class StrictStore(FakeEventStore):
        def iter_events(self, *, event_type=None, **kwargs):
            assert event_type in {"payment_created", "payment_succeeded", "payment_failed", "payment_captured"}
            return super().iter_events(event_type=event_type, **kwargs)

    store = StrictStore([
        _payment_event(event_type="payment_succeeded", product_id="crm-pro", status="succeeded", timestamp_ms=100),
        _payment_event(event_type="payment_failed", product_id="hr-pro", status="failed", timestamp_ms=200),
    ])
    assert latest_payment_status(event_store=store, tenant_id="business-a", user_id="user-1", product_id="crm-pro")["status"] == "succeeded"


def test_indexed_payment_read_uses_one_current_scoped_lookup():
    class IndexedStore:
        def __init__(self):
            self.calls = []
            self.event = None

        def latest_product_event(self, **kwargs):
            self.calls.append(kwargs)
            return self.event

        def iter_events(self, **kwargs):
            pytest.fail("indexed payment lookup must not scan history")

        def latest_event(self, **kwargs):
            pytest.fail("indexed payment lookup must not read watermark")

    store = IndexedStore()
    def read():
        return latest_payment_status(event_store=store, tenant_id="business-a",
                                     user_id="user-1", product_id="crm-pro")

    assert read() == {"status": "none", "product_id": "crm-pro"}
    store.event = _payment_event(event_type="payment_succeeded", product_id="crm-pro",
                                 status="succeeded", timestamp_ms=100)
    assert read()["status"] == "succeeded"
    assert len(store.calls) == 2
    assert store.calls[0]["tenant_id"] == "business-a"
    assert store.calls[0]["user_id"] == "user-1"
    assert store.calls[0]["product_id"] == "crm-pro"
    store.event = _payment_event(event_type="payment_succeeded", product_id="hr-pro",
                                 status="succeeded", timestamp_ms=101)
    with pytest.raises(ValueError, match="scope mismatch"):
        read()


def test_postgres_payment_lookup_is_one_parameterized_statement():
    from runtime.platform.event_store.postgres_event_store import PostgresEventStore

    class Port:
        def __init__(self):
            self.calls = []

        def fetchone(self, sql, params):
            self.calls.append((sql, params))
            return None

    store = PostgresEventStore("unused")
    port = Port()
    store._port = port
    assert store.latest_product_event(tenant_id="business-a", user_id="user-1",
                                      event_types=("payment_created", "payment_failed"),
                                      product_id="crm-pro") is None
    assert len(port.calls) == 1
    sql, params = port.calls[0]
    assert "CROSS JOIN LATERAL" in sql
    assert "tenant_id = %s AND user_id = %s" in sql
    assert "LIMIT 1" in sql
    assert params == (["payment_created", "payment_failed"], "business-a", "user-1", "crm-pro")


def test_live_postgres_payment_lookup_scope_and_latency():
    import json
    import os
    from time import perf_counter
    from uuid import uuid4

    from runtime.platform.event_store.postgres_event_store import PostgresEventStore

    dsn = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_DSN")
    if not dsn or os.getenv("POSTGRES_LIVE_PROOF_REQUIRED", "").lower() not in {"1", "true", "yes", "required", "enabled"}:
        pytest.skip("isolated PostgreSQL release proof required")
    tenant = "payment-proof-" + uuid4().hex
    with PostgresEventStore(dsn, enabled=True) as store:
        port = store._db
        try:
            port.execute(
                """INSERT INTO events
                   (event_id, tenant_id, user_id, source, event_type, timestamp_ms, decision_id, correlation_id, payload_json)
                   SELECT %s || n::text, %s, 'user-1', 'payment-proof',
                          'payment_succeeded', n, '', '',
                          json_build_object('status', 'succeeded', 'metadata',
                              json_build_object('product_id', CASE WHEN n = 1 THEN 'wanted' ELSE 'other' END))::text
                   FROM generate_series(1, 2000) AS n""",
                (tenant, tenant),
            )
            # Verify the product index is usable for a rare product.
            port.execute("SET LOCAL enable_seqscan = off")
            plan = port.fetchall(
                """EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT)
                   SELECT event_id FROM events
                   WHERE tenant_id = %s AND user_id = 'user-1'
                     AND event_type = 'payment_succeeded' AND timestamp_ms >= 0
                     AND COALESCE(NULLIF(btrim(payload_json::jsonb #>> '{metadata,product_id}'), ''),
                                  btrim(payload_json::jsonb ->> 'product_id')) = 'wanted'
                   ORDER BY timestamp_ms DESC, event_id ASC LIMIT 1""",
                (tenant,),
            )
            plan_text = "\n".join(str(row[0]) for row in plan)
            assert "idx_events_tenant_user_type_product_ts" in plan_text, plan_text
            port.execute("SET LOCAL enable_seqscan = on")
            print(plan_text)
            # All test writes remain in the adapter's transaction and are rolled back.
            start = perf_counter()
            result = latest_payment_status(event_store=store, tenant_id=tenant, user_id="user-1", product_id="wanted")
            indexed_ms = (perf_counter() - start) * 1000
            assert result["status"] == "succeeded"
            assert result["product_id"] == "wanted"
            start = perf_counter()
            history = list(store.iter_events(tenant_id=tenant, user_id="user-1", event_type="payment_succeeded"))
            legacy_ms = (perf_counter() - start) * 1000
            assert len(history) == 2000
            assert latest_payment_status(event_store=store, tenant_id=tenant, user_id="other-user", product_id="wanted")["status"] == "none"
            assert latest_payment_status(event_store=store, tenant_id=tenant, user_id="user-1", product_id="absent")["status"] == "none"
            print(json.dumps({"payment_lookup_ms": indexed_ms, "history_read_ms": legacy_ms, "history_rows": len(history)}))
        finally:
            port.rollback()
