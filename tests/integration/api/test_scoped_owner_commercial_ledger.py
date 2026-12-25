"""Owner native manual records -> canonical SQLite event spine -> scoped cockpit/readback."""
from __future__ import annotations

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.business_flows import admin
from application.business_flows.projection import flow_payloads
from application.organization.registry import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.execution.context import execution_business_scope
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin, handle_business_ops_summary
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


@pytest.mark.parametrize("role_flag", ["0", "1"])
def test_scoped_owner_books_and_reports_survive_lost_ack_and_deny_foreign_business(tmp_path, monkeypatch, role_flag):
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", role_flag)
    path, now = str(tmp_path / "commercial.sqlite"), int(time.time()*1000)
    with SqliteEventStore(path) as store:
        owners = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
        for business, actor in (("a", "owner-a"), ("b", "owner-b")):
            owners.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key=business)
            store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "tenant-admin",
                "payload": {"target_user_id": actor, "role": "owner", "business_id": business, "enabled": True}})
        store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "tenant-admin",
            "payload": {"target_user_id": "marketer", "role": "marketer", "business_id": "b", "enabled": True}})
        # Historical unattributed rows cannot migrate silently to a selected business.
        store.append_event({"tenant_id": "t", "event_type": "business_admin@v1", "timestamp_ms": now-10,
            "payload": {"step": "payment_recorded", "payment_id": "legacy", "customer_id": "legacy", "offering": "SECRET-LEGACY",
                        "reference": "legacy", "amount_minor": 88800, "currency": "RUB"}})

        def invoke(handler, actor, scope, op, arg="", *, ack=True, persist=True, signed_scope=None):
            replies = []
            def record(**kw):
                if persist:
                    store.append_event({"tenant_id": "t", "timestamp_ms": now-1, **kw})
                return {"ok": True}  # deliberately allow false positive in one test
            def reply(**kw):
                replies.append(kw["text"])
                if ack and kw.get("track_event_type"):
                    record(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=actor)
                return {"ok": ack, **({"router_evidence": {"source": "telegram", "message_id": len(replies)}} if ack else {})}
            env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
            body = {"tenant_id": "t", "user_id": actor, "business_id": scope, "op": op, "arg": arg}
            with execution_business_scope(scope if signed_scope is None else signed_scope):
                result = handler(body, SimpleNamespace(track_event=record, send_message=reply), env, event_store=store, now_ms=now)
            return result, replies[-1] if replies else ""

        # Same merchant-supplied reference, different business: independent evidence and amount.
        _, text = invoke(handle_business_admin, "owner-a", "a", "pay", "Оффер A | 123 RUB | SAME-REF", ack=False)
        assert "123" in text
        _, text = invoke(handle_business_admin, "owner-a", "a", "pay", "Оффер A | 123 RUB | SAME-REF")
        assert "уже записан" in text
        _, text = invoke(handle_business_admin, "owner-b", "b", "pay", "SECRET-B | 987 RUB | SAME-REF")
        assert "987" in text and "уже записан" not in text
        bad, msg = invoke(handle_business_admin, "owner-a", "a", "pay", "Оффер A | 70 RUB | BAD-ACK", persist=False)
        assert not bad["ok"] and "не подтверждена" in msg
        for handler, op, arg in ((handle_business_admin, "pay", "Оффер | 50 RUB | FORGED"), (handle_business_ops_summary, "outcomes", ""),
                                  (handle_business_ops_summary, "cockpit", "cpm:payments:0")):
            denied, body = invoke(handler, "owner-a", "b", op, arg)
            assert not denied["ok"] and "SECRET-B" not in body
            denied, body = invoke(handler, "owner-a", "a", op, arg, signed_scope="b")
            assert not denied["ok"] and "SECRET-B" not in body
        for op, arg in (("outcomes", ""), ("economics", ""), ("journey", ""), ("cockpit", "cpm:payments:0")):
            ok, msg = invoke(handle_business_ops_summary, "owner-a", "a", op, arg)
            assert ok["ok"] and "SECRET-B" not in msg and "SECRET-LEGACY" not in msg, (op, ok, msg)
            if op in {"outcomes", "economics", "cockpit"}:
                assert "987" not in msg and "888" not in msg and "123" in msg
        assert not invoke(handle_business_ops_summary, "marketer", "b", "outcomes")[0]["ok"]
        assert invoke(handle_business_ops_summary, "marketer", "b", "economics")[0]["ok"]
        # Customer-facing result cannot be re-credited to another scope; an attempted refund in b never reaches a.
        a = admin.replay(flow_payloads(store, tenant_id="t", event_type="business_admin@v1", business_id="a"))
        assert len(a.payments) == 1
        ok, text = invoke(handle_business_admin, "owner-a", "a", "refund", "SAME-REF | 23 | REV1")
        assert ok["ok"] and "Возврат" in text
        store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "tenant-admin",
            "payload": {"target_user_id": "owner-a", "role": "owner", "business_id": "a", "enabled": False}})
        revoked, msg = invoke(handle_business_ops_summary, "owner-a", "a", "economics")
        assert not revoked["ok"] and "123" not in msg
    with SqliteEventStore(path) as store:
        a = admin.replay(flow_payloads(store, tenant_id="t", event_type="business_admin@v1", business_id="a"))
        b = admin.replay(flow_payloads(store, tenant_id="t", event_type="business_admin@v1", business_id="b"))
        assert len(a.payments) == len(b.payments) == 1
        assert next(iter(a.payments.values())).remaining_minor == 10000
        assert next(iter(b.payments.values())).remaining_minor == 98700
