"""Private Telegram ingress, existing CRM and booking projection, durable referral evidence."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.business_flows import bookings as bk
from application.business_flows import partners as pt
from application.business_flows.projection import flow_payloads
from application.organization.registry import OrganizationRegistry
from core.actions.catalog import build_schema_registry
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.entrypoints.telegram_longpoll import _world_state_from_update
from runtime.execution.context import execution_business_scope
from runtime.handler_impl.domains.business_flow_ops import (
    handle_bookings,
    handle_business_admin,
    handle_offer_ladder,
    handle_partners,
)
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.secret_vault import InMemorySecretVault


@pytest.mark.parametrize("role_flag", ["0", "1"])
def test_real_telegram_referral_visits_and_booking_result_are_scoped(tmp_path, monkeypatch, role_flag):
    monkeypatch.setenv("PUBLIC_BOT_USERNAME", "ExampleTestBot")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", role_flag)
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", role_flag)
    monkeypatch.setattr("runtime.entrypoints.telegram_longpoll._configured_telegram_tenant_id", lambda: "t")
    now = int(time.time() * 1000)
    path = str(tmp_path / "referral.db")
    claims, vault = InMemoryIdempotencyStore(), InMemorySecretVault()
    with SqliteEventStore(path) as store:
        owners = OrganizationRegistry(event_store=store, idempotency_store=claims)
        crm = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        for business, actor in (("a", "100"), ("b", "200")):
            owners.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key=business)
            store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "root",
                "payload": {"target_user_id": actor, "role": "owner", "business_id": business, "enabled": True}})
            store.append_event({"tenant_id": "t", "event_type": "bookings@v1", "timestamp_ms": now,
                "payload": {"step": "slot_opened", "business_id": business, "slot_id": "same",
                            "title": f"ONLY-{business}", "starts_at_ms": now + 3600000, "duration_min": 30}})
        reply = []
        seq = 0

        def run(actor, command="", scope="", *, callback="", forged_scope=None, group=False, persist=True):
            nonlocal seq
            seq += 1
            reply.clear()
            msg = {"message_id": seq, "date": 1700000000, "chat": {"id": -100 if group else int(actor)}, "from": {"id": int(actor)}, "text": command}
            update = {"update_id": seq, **({"callback_query": {"id": str(seq), "from": msg["from"], "message": msg, "data": callback}} if callback else {"message": msg})}
            state = _world_state_from_update(update)
            settings = {"sales:business": {"business_id": scope}} if scope else {}
            state = replace(state, user={**state.user, "roles": ["owner"] if actor in {"100", "200"} else [], "settings": settings})
            action = UnifiedTelegramPolicyV3().propose(state)
            body = {"tenant_id": "t", **action.payload}
            build_schema_registry().validate(action.action, body)
            if forged_scope is not None:
                body["business_id"] = forged_scope

            def track(**kw):
                if persist:
                    store.append_event({"tenant_id": "t", "timestamp_ms": now + seq, **kw})
                return {"ok": True}

            def send(**kw):
                reply.append(kw)
                if kw.get("track_event_type"):
                    track(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=actor)
                return {"ok": True, "router_evidence": {"source": "telegram", "message_id": seq}}

            def ensure(**kw):
                result = crm.ensure_customer_identity(tenant_id=kw["tenant_id"], business_id=kw["business_id"],
                    channel=kw["channel"], external_subject=kw["external_subject"], correlation_id=kw["correlation_id"])
                return {"ok": True, "customer_id": result.customer.customer_id}

            env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
            fx = SimpleNamespace(track_event=track, send_message=send, ensure_customer_identity=ensure)
            with execution_business_scope(scope if scope else None):
                if action.action == "bookings@v1":
                    out = handle_bookings(body, fx, env, event_store=store, now_ms=now)
                else:
                    handler = {"partners@v1": handle_partners, "offer_ladder@v1": handle_offer_ladder, "business_admin@v1": handle_business_admin}[action.action]
                    out = handler(body, fx, env, event_store=store)
            return out, reply[-1] if reply else {}

        for business, actor in (("a", "100"), ("b", "200")):
            assert run(actor, "/partner_add Studio | wellness | 1 | existing | @studio", business)[0]["ok"]
        def token(actor, business):
            text = run(actor, "/partner_ref 1", business)[1]["text"]
            assert "https://t.me/exampletestbot?start=" in text
            return re.search(r"cpg_[a-f0-9]{12}", text).group()
        a, b = token("100", "a"), token("200", "b")
        assert a != b
        # Identical local candidate/quote references do not bleed across business selection.
        pid = next(iter(pt.replay(flow_payloads(store, tenant_id="t", business_id="a", event_type="partners@v1"))))
        def quote(actor, business):
            run(actor, "/setting partner_budget_limit_minor.rub=1000", business)
            return re.search(r"pq_[a-f0-9]{24}", run(actor, f"/partner_quote {pid} | 1000 | RUB | scope", business)[1]["text"]).group()
        qa, qb = quote("100", "a"), quote("200", "b")
        assert qa != qb
        assert "not_found" in run("100", "/partner_approve " + qb, "a")[1]["text"]
        assert "согласование записано" in run("100", "/partner_approve " + qa, "a")[1]["text"]
        assert "согласование записано" in run("200", "/partner_approve " + qb, "b")[1]["text"]
        invitation = run("100", "/partner_invite " + pid, "a")[1]["text"]
        secret = re.search(r"/partner_join ([a-zA-Z0-9_-]+)", invitation).group(1)
        assert not run("400", "/partner_join " + secret, "b", forged_scope="b")[0]["ok"]
        assert "Контакт подтверждён" in run("400", "/partner_join " + secret)[1]["text"]
        assert "Сообщение принято" in run("400", "/partner_message PrivateMessage")[1]["text"]
        assert "PrivateMessage" in run("100", "/partner_inbox", "a")[1]["text"]
        assert "PrivateMessage" not in run("200", "/partner_inbox", "b")[1]["text"]

        assert not run("100", "/partner_ref 1", "a", forged_scope="b")[0]["ok"]
        assert not run("300", "/start " + a, group=True)[0]["ok"]
        assert "сотрудником" in run("100", "/start " + a)[1]["text"]
        assert "недоступна" in run("300", "/start " + a, "b", forged_scope="b")[1]["text"]
        assert not run("300", "/start " + a, persist=False)[0]["ok"]
        first = run("300", "/start " + a)[1]
        assert "Вы пришли" in first["text"]
        cb = first["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        assert len(cb.encode()) <= 64
        assert "Сначала" in run("301", callback=cb)[1]["text"]
        again = run("300", "/start " + a)[1]
        assert again["reply_markup"] == first["reply_markup"]
        assert "недоступна" in run("300", callback=cb, forged_scope="b")[1]["text"]
        assert "Запись изменилась" in run("300", callback=cb, persist=False)[1]["text"]
        ok, answer = run("300", callback=cb)
        assert ok["ok"] and "Вы записаны" in answer["text"]
        assert answer["callback_query_id"]
        assert "недоступна" in run("300", callback=cb)[1]["text"]
        assert not run("100", "/partner_result " + a + " fabricated", "a")[0]["ok"]
        text = run("100", "/partner_ref 1", "a")[1]["text"]
        assert "Переходы: 1 · Клиенты: 1 · Подтверждённые записи: 1" in text
        assert "Переходы: 0 · Клиенты: 0 · Подтверждённые записи: 0" in run("200", "/partner_ref 1", "b")[1]["text"]
        assert "ONLY-b" not in text
    with SqliteEventStore(path) as store:
        crm = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        a_facts = flow_payloads(store, tenant_id="t", business_id="a", event_type="bookings@v1")
        b_facts = flow_payloads(store, tenant_id="t", business_id="b", event_type="bookings@v1")
        assert bk.replay(a_facts)["same"].customer_id == "300"
        assert bk.replay(b_facts)["same"].status == "open"
        lead_facts = [p for p in flow_payloads(store, tenant_id="t", business_id="a", event_type="sales_pipeline@v1") if p.get("step") == "lead_inbound"]
        assert len(lead_facts) == 1 and lead_facts[0]["origin"] == "partner_referral"
        assert not flow_payloads(store, tenant_id="t", business_id="b", event_type="sales_pipeline@v1")
        assert len([p for p in a_facts if p.get("step") == "partner_referral_opened"]) == 1
        ref = next(p for p in a_facts if p.get("step") == "partner_referral_opened")
        assert pt.verified_referral_counts(a_facts, ref["partner_id"]) == (1, 1, 1)
        assert crm.get_customer(tenant_id="t", business_id="a", customer_id=ref["crm_customer_id"]).customer.customer_id == ref["crm_customer_id"]
