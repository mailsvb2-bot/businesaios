from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest

from contracts.order import OrderLifecycleStatus
from lead_outcomes.client_outcome_order_store import OrderStore
from runtime.platform.client_outcome_persistence import ClientOutcomePersistenceOwner
from runtime.platform.client_outcome_postgres_registry import PostgresJsonRegistryBackend
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tests.integration.api.test_phase18_commercial_order_journey import buy, make_service

RECEIPT = {"source": "telegram", "receipt_id": "msg-1"}


def _paid(service, scope, invoices, pid):
    first = buy(service, scope, pid)
    invoices.record_payment(**scope, invoice_id=first.invoice_id, idempotency_key="all", amount_minor=85000)
    return first


def _fulfil(service, scope, order_id, *, psp=True, reversed_payment=False, evidence=RECEIPT):
    if evidence is RECEIPT:
        link = service.orders.get_order_specialization(**scope, order_id=order_id)
        evidence = {**scope, "order_id": order_id, **RECEIPT,
                    **{key: link[key] for key in ("invoice_id", "customer_id", "program_id")}}
    return service.record_fulfilment(
        **scope, order_id=order_id, delivery_evidence=evidence,
        payment_evidence_reader=lambda **_: psp, reversal_reader=lambda **_: reversed_payment,
        occurred_at_ms=4_000_000_000_000,
    )


def test_fulfilment_requires_receipt_and_verified_payment_then_keeps_access():
    service, scope, pid, _offers, orders, invoices, _leads = make_service()
    first = buy(service, scope, pid)
    with pytest.raises(ValueError, match="not_ready:invoice_not_paid"):
        _fulfil(service, scope, first.order_id)
    invoices.record_payment(**scope, invoice_id=first.invoice_id, idempotency_key="all", amount_minor=85000)
    with pytest.raises(ValueError, match="delivery_evidence_required"):
        _fulfil(service, scope, first.order_id, evidence={"source": "telegram"})
    with pytest.raises(ValueError, match="psp_not_verified"):
        _fulfil(service, scope, first.order_id, psp=False)
    done = _fulfil(service, scope, first.order_id)
    assert done.lifecycle_status is OrderLifecycleStatus.FULFILLED
    ready = service.execution_readiness(**scope, order_id=first.order_id,
                                        payment_evidence_reader=lambda **_: True, reversal_reader=lambda **_: False)
    assert ready.eligible
    reversed_ = service.execution_readiness(**scope, order_id=first.order_id,
                                            payment_evidence_reader=lambda **_: True, reversal_reader=lambda **_: True)
    assert reversed_.reason == "payment_reversed_or_disputed"


class _SqlitePgPort:
    """Executes the backend's PostgreSQL SQL on sqlite (same ON CONFLICT/RETURNING dialect)."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    @contextmanager
    def transaction(self):
        try:
            yield self
        except Exception:
            self.conn.rollback()
            raise
        self.conn.commit()

    def _run(self, sql, params=None):
        sql = sql.replace("%s", "?").replace("BIGINT", "INTEGER").replace("CAST(payload_json AS JSONB)", "payload_json")
        if sql.strip().startswith("CREATE"):
            self.conn.executescript(sql)
            return self.conn.cursor()
        return self.conn.execute(sql, params or ())

    def execute(self, sql, params=None):
        self._run(sql, params)

    def fetchone(self, sql, params=None):
        return self._run(sql, params).fetchone()

    def fetchall(self, sql, params=None):
        return self._run(sql, params).fetchall()


def _pg_backend(namespace="order"):
    conn = sqlite3.connect(":memory:")
    return PostgresJsonRegistryBackend(namespace=namespace, port_factory=lambda: _SqlitePgPort(conn))


def test_postgres_backend_contract_matches_sqlite_registry():
    backend = _pg_backend()
    backend.register_unique("k", {"v": 1})
    with pytest.raises(ValueError, match="duplicate"):
        backend.register_unique("k", {"v": 2})
    assert backend.compare_and_replace("k", {"v": 9}, {"v": 3}) is False
    assert backend.compare_and_replace("k", {"v": 1}, {"v": 3}) is True
    backend.replace("a", [1])
    assert backend.items() == (("a", [1]), ("k", {"v": 3}))
    assert backend.maybe_get("missing") is None
    with pytest.raises(KeyError):
        backend.get("missing")


def test_order_store_runs_on_postgres_backend_with_event_spine():
    from contracts.order import Order

    store = OrderStore(backend=_pg_backend(), event_store=MemoryEventStore(), require_event_spine=True)
    order = store.create_order(Order(order_id="o1", tenant_id="t", business_id="b", order_kind="k",
                                     state_key="s", created_at_ms=1, updated_at_ms=1), specialization={})
    assert store.get_canonical_order(order_id="o1", tenant_id="t", business_id="b") == order
    done = store.transition_order(order_id="o1", tenant_id="t", business_id="b",
                                  lifecycle_status="fulfilled", occurred_at_ms=2)
    assert done.lifecycle_status is OrderLifecycleStatus.FULFILLED


def test_backend_selection_is_explicit_and_fails_closed(monkeypatch):
    monkeypatch.setenv("BUSINESAIOS_CLIENT_OUTCOME_BACKEND", "postgres")
    monkeypatch.delenv("POSTGRES_DSN", raising=False)
    with pytest.raises(RuntimeError, match="requires POSTGRES_DSN"):
        ClientOutcomePersistenceOwner.default()
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://u@h/db")
    assert isinstance(ClientOutcomePersistenceOwner.default().registry("order"), PostgresJsonRegistryBackend)
    monkeypatch.setenv("BUSINESAIOS_CLIENT_OUTCOME_BACKEND", "mysql")
    with pytest.raises(RuntimeError, match="unsupported"):
        ClientOutcomePersistenceOwner.default()


@pytest.mark.parametrize("same_target", [True, False])
def test_order_transition_cas_recovers_winner_or_rejects_conflict(monkeypatch, same_target):
    from contracts.order import Order

    backend = _pg_backend()
    events = MemoryEventStore()
    store = OrderStore(backend=backend, event_store=events)
    other = OrderStore(backend=backend, event_store=events)
    scope = dict(order_id="race", tenant_id="t", business_id="b")
    store.create_order(Order(**scope, order_kind="k", state_key="s",
                             created_at_ms=1, updated_at_ms=1))
    original = backend.compare_and_replace

    def competing_write(key, expected, candidate):
        monkeypatch.setattr(backend, "compare_and_replace", original)
        other.transition_order(**scope, lifecycle_status="fulfilled" if same_target else "cancelled",
                               occurred_at_ms=2)
        return original(key, expected, candidate)

    monkeypatch.setattr(backend, "compare_and_replace", competing_write)
    if same_target:
        assert store.transition_order(**scope, lifecycle_status="fulfilled",
                                      occurred_at_ms=3).terminal_at_ms == 2
    else:
        with pytest.raises(RuntimeError, match="order_transition_concurrent_conflict"):
            store.transition_order(**scope, lifecycle_status="fulfilled", occurred_at_ms=3)
    assert store.get_canonical_order(**scope).terminal_at_ms == 2


def test_order_transition_repairs_event_spine_after_durable_commit(monkeypatch):
    from contracts.order import Order
    from core.events.event_types import ORDER_FULFILLED

    backend, events = _pg_backend(), MemoryEventStore()
    store = OrderStore(backend=backend, event_store=events)
    scope = dict(order_id="recovery", tenant_id="t", business_id="b")
    store.create_order(Order(**scope, order_kind="k", state_key="s",
                             created_at_ms=1, updated_at_ms=1))
    original = events.append_event

    def unavailable(event):
        if event["event_type"] == ORDER_FULFILLED:
            raise ConnectionError("event spine temporarily unavailable")
        return original(event)

    monkeypatch.setattr(events, "append_event", unavailable)
    with pytest.raises(ConnectionError):
        store.transition_order(**scope, lifecycle_status="fulfilled", occurred_at_ms=2)
    assert store.get_canonical_order(**scope).lifecycle_status is OrderLifecycleStatus.FULFILLED
    monkeypatch.setattr(events, "append_event", original)
    reopened = OrderStore(backend=backend, event_store=events)
    assert reopened.transition_order(**scope, lifecycle_status="fulfilled", occurred_at_ms=3).terminal_at_ms == 2
    assert len(list(events.iter_events(tenant_id="t", start_ms=0, event_type=ORDER_FULFILLED))) == 1


@pytest.mark.parametrize("kind", ["memory", "sqlite", "postgres_sql"])
def test_fulfilment_receipt_cannot_be_reused_across_orders(tmp_path, kind):
    from contracts.order import Order
    from runtime.platform.client_outcome_sqlite_core import SQLiteJsonRegistryBackend, _SQLiteOwner

    backend = None
    if kind == "sqlite":
        backend = SQLiteJsonRegistryBackend(namespace="order", owner=_SQLiteOwner(tmp_path / "orders.db"))
    elif kind == "postgres_sql":
        backend = _pg_backend()
    store = OrderStore(backend=backend)

    def prepare(order_id, tenant="t", source="telegram"):
        scope = dict(order_id=order_id, tenant_id=tenant, business_id="b")
        links = dict(invoice_id=f"invoice-{order_id}", customer_id="c", program_id="p")
        store.create_order(Order(**scope, order_kind="commercial_program", state_key=f"state-{order_id}",
                                 created_at_ms=1, updated_at_ms=1), specialization=links)
        return dict(**scope, lifecycle_status="fulfilled", occurred_at_ms=2,
                    fulfilment_evidence={**scope, **links, "source": source, "receipt_id": "same-receipt"})

    first, second = prepare("first"), prepare("second")
    result = store.transition_order(**first)
    assert store.transition_order(**first) == result
    with pytest.raises(ValueError, match="commercial_order_fulfilment_evidence_reused"):
        store.transition_order(**second)
    assert store.get_canonical_order("second").lifecycle_status is OrderLifecycleStatus.ACTIVE
    assert store.transition_order(**prepare("other-tenant", tenant="other")).lifecycle_status is OrderLifecycleStatus.FULFILLED
    assert store.transition_order(**prepare("other-source", source="vk")).lifecycle_status is OrderLifecycleStatus.FULFILLED
