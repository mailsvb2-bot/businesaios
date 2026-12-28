"""Actual canonical append-order read on all stores, including equal-millisecond facts."""
import os
from contextlib import nullcontext
from uuid import uuid4

import pytest

from application.ontology import EventFactLifecycleWriter, read_event_fact_rows
from runtime.messaging.conversation_registry import (
    CONVERSATION_ACTIVITY_OBSERVED,
    CONVERSATION_CREATED,
    ConversationProjector,
)
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("backend",["memory","sqlite","postgres"])
def test_equal_timestamp_create_activity_preserves_durable_order(tmp_path,backend):
    dsn=os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend=="postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory={"memory":lambda:nullcontext(MemoryEventStore()),"sqlite":lambda:SqliteEventStore(str(tmp_path/"events.sqlite")),"postgres":lambda:PostgresEventStore(dsn,enabled=True)}[backend]
    scope={"tenant_id":"ontology-order-"+uuid4().hex,"business_id":"business"}
    selection=dict(**scope,entity_id="conversation",source="conversation_registry",occurred_at_ms=1000,observed_at_ms=1000)
    with factory() as store:
        for fid,kind,payload in (("z-created",CONVERSATION_CREATED,{"customer_id":"customer","channel":"telegram","route_digest":"a"*64}),
                                 ("a-activity",CONVERSATION_ACTIVITY_OBSERVED,{"contact_digest":"b"*64})):
            store.append_event(EventFactLifecycleWriter.plan_event(**selection,fact_id=scope["tenant_id"]+fid,fact_type=kind,payload={"schema_version":1,**payload}))
        rows=read_event_fact_rows(store,**scope,fact_types=frozenset({CONVERSATION_CREATED,CONVERSATION_ACTIVITY_OBSERVED}),entity_id="conversation",order_by_append=True)
        assert [r["fact_type"] for r in rows]==[CONVERSATION_CREATED,CONVERSATION_ACTIVITY_OBSERVED]
        current=ConversationProjector(store).get(**scope,conversation_id="conversation")
        assert current.activity_count==1 and current.last_activity_at_ms==1000 and current.created_at_ms==1000


@pytest.mark.parametrize("backend",["memory","sqlite","postgres"])
def test_equal_timestamp_invoice_lifecycle_uses_durable_tiebreak(tmp_path,backend):
    from datetime import UTC, datetime

    from billing.invoice_lifecycle import CommercialInvoiceEnvelope, InvoiceLifecycleService, InvoiceLifecycleStatus
    from billing.invoice_registry import (
        INVOICE_CREATED,
        INVOICE_ISSUED,
        INVOICE_PAYMENT_RECORDED,
        InvoiceProjector,
        _payload,
    )

    dsn=os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend=="postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory={"memory":lambda:nullcontext(MemoryEventStore()),"sqlite":lambda:SqliteEventStore(str(tmp_path/"invoices.sqlite")),"postgres":lambda:PostgresEventStore(dsn,enabled=True)}[backend]
    scope={"tenant_id":"invoice-order-"+uuid4().hex,"business_id":"business"}
    selection=dict(**scope,entity_id="invoice",source="invoice_registry",occurred_at_ms=1000,observed_at_ms=1000)
    lifecycle=InvoiceLifecycleService()
    draft=CommercialInvoiceEnvelope(**scope,invoice_id="invoice",currency="RUB",subtotal_minor=100,total_minor=100)
    issued=lifecycle.issue(draft,issued_at=datetime.fromtimestamp(1,tz=UTC))
    paid=lifecycle.record_payment(issued,amount_minor=100)
    with factory() as store:
        for fid,kind,snapshot in (("z-created",INVOICE_CREATED,draft),("y-issued",INVOICE_ISSUED,issued),("a-paid",INVOICE_PAYMENT_RECORDED,paid)):
            store.append_event(EventFactLifecycleWriter.plan_event(**selection,fact_id=scope["tenant_id"]+fid,fact_type=kind,payload=_payload(snapshot)))
        rows=read_event_fact_rows(store,**scope,fact_types=frozenset({INVOICE_CREATED,INVOICE_ISSUED,INVOICE_PAYMENT_RECORDED}),entity_id="invoice")
        assert [r["fact_type"] for r in rows]==[INVOICE_CREATED,INVOICE_ISSUED,INVOICE_PAYMENT_RECORDED]
        current=InvoiceProjector(store).get(**scope,invoice_id="invoice")
        assert current.status==InvoiceLifecycleStatus.PAID and current.paid_minor==100
