"""Private Telegram ingress, existing CRM and booking projection, durable referral evidence."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.business_flows import bookings as bk
from application.business_flows import event_notifications as booking_delivery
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


@pytest.mark.parametrize("channel", ["vk", "max"])
@pytest.mark.parametrize("canonical_ingress", [False, True])
def test_signed_native_referral_booking_and_receipt(channel, canonical_ingress, tmp_path, monkeypatch):
    """Real signed HTTP, native policy and persisted CRM/booking, offline vendor boundary."""
    import json

    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
    from application.business_autonomy.provider_catalog import provider_map
    from application.decision_runtime.flow import build_payload
    from runtime.business_autonomy.provider_http_live_clients import build_live_http_transports
    from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
    from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
    from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
    from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
    from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
    from runtime.messaging.bridge import _bind_native_provider_context
    from runtime.messaging.outbound_message import OutboundMessage
    from security.secret_contract import SecretRef

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-referral-signature")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    provider = provider_map()[channel + "_messaging"]
    account, secret = "123456", "fixture-secret"
    claims, vault = InMemoryIdempotencyStore(), InMemorySecretVault()
    now = int(time.time() * 1000)
    path = str(tmp_path / "referral-native.db")
    with SqliteEventStore(path) as store:
        owners = OrganizationRegistry(event_store=store, idempotency_store=claims)
        crm = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        tokens, partner_ids, sent, actions = {}, {}, [], []
        def facts(event_type, business="a"):
            return flow_payloads(store, tenant_id="t", business_id=business, event_type=event_type)
        for business, staff in (("a", "100"), ("b", "200")):
            owners.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key=business)
            for k, v in (("webhook_secret", secret), ("access_token", "test-token"), ("group_id" if channel == "vk" else "bot_id", account)):
                vault.seed_plaintext(ref=SecretRef(tenant_id="t", connector_id=provider.connector_id, scope=business,
                    secret_name=f"{provider.connector_id}.{k}"), plaintext=v)
            store.append_event({"tenant_id": "t", "event_type": "admin_role_set", "user_id": "root",
                "payload": {"target_user_id": staff, "role": "owner", "business_id": business, "enabled": True}})
            partner = pt.parse_partner("Studio | wellness | 1 | existing | @studio")
            store.append_event({"tenant_id": "t", "event_type": "partners@v1", "payload": {**partner, "business_id": business}})
            tokens[business] = "cpg_" + pt.referral_token("t", partner["partner_id"], business)
            partner_ids[business] = partner["partner_id"]
            store.append_event({"tenant_id": "t", "event_type": "bookings@v1", "timestamp_ms": now,
                "payload": {"step": "slot_opened", "business_id": business, "slot_id": "same", "title": f"ONLY-{business}",
                    "starts_at_ms": now + 3600000, "duration_min": 30}})

        class Effects:
            def track_event(self, **kw):
                store.append_event({"tenant_id": "t", "timestamp_ms": now, **kw})
                return {"ok": True}
            def send_message(self, **kw):
                sent.append(kw)
                return {"ok": True, "router_evidence": {"source": "synthetic", "message_id": len(sent)}}
            def ensure_customer_identity(self, **kw):
                pytest.fail("native referral must reuse the signed ingress's verified CRM identity")
        class Core:
            def issue(self, state):
                action = UnifiedTelegramPolicyV3().propose(state)
                assert action.action == "bookings@v1", action
                _, payload = build_payload(state=state, out=action, pinned_world_model_meta={}, tenant_id="t",
                    product_id=None, domain=None, product_version=None, actor_id=state.user_id)
                build_schema_registry().validate(action.action, payload)
                actions.append(payload)
                return SimpleNamespace(decision=SimpleNamespace(decision_id="dec-"+state.transport_message_id,
                    correlation_id=state.correlation_id or "test", action=action.action, payload=payload))
        fx = Effects()
        class Executor:
            def execute(self, envelope):
                return handle_bookings(envelope.decision.payload, fx, envelope, event_store=store, now_ms=now)
        from application.lead.registry import LeadRegistry
        from runtime.messaging.conversation_registry import ConversationRegistry
        from runtime.messaging.message_registry import MessageRegistry
        leads = LeadRegistry(event_store=store,idempotency_store=claims)
        canonical = {"lead_registry":leads,"conversation_registry":ConversationRegistry(event_store=store,idempotency_store=claims,customer_registry=crm),"message_registry":MessageRegistry(event_store=store,idempotency_store=claims)} if canonical_ingress else {}
        svc = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
            replay_guard=ProviderWebhookReplayGuard(claims), customer_registry=crm, **canonical,
            inbound_processor=ProviderWebhookInboundProcessor(decision_core=Core(), executor=Executor()))
        class Handler:
            def ingest_provider_webhook(self, *, payload):
                result = svc.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                    body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode(), headers=payload["headers"],
                    event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
                return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": svc.transport_ack_safe(result),
                        "response_body": svc.webhook_runtime.response_body(provider=provider, tenant_id=payload["tenant_id"],
                            business_id=payload["business_id"], body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode())}
        router, app = APIRouter(), FastAPI()
        register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
        app.include_router(router)
        with TestClient(app, raise_server_exceptions=False) as client:
            seq = 0
            def post(text, actor="300", business="a", *, forged=False, group=False, foreign_account=False, repeat=None):
                nonlocal seq
                seq += 1
                used = repeat or seq
                bot = "987654" if foreign_account else account
                raw = ({"type": "message_new", "group_id": int(bot), "event_id": f"v{used}", "secret": "wrong" if forged else secret,
                        "object": {"message": {"from_id": int(actor), "peer_id": int(actor) if not group else 2000000123, "text": text, "id": used}}}
                    if channel == "vk" else {"update_type": "message_created", "message": {"sender": {"user_id": int(actor), "is_bot": False},
                        "recipient": {"user_id": int(bot), "chat_id": int(actor)+1600, "chat_type": "chat" if group else "dialog"},
                        "body": {"mid": f"max-{used}", "text": text}}})
                headers = {} if channel == "vk" else {"X-Max-Bot-Api-Secret": "wrong" if forged else secret}
                return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=json.dumps(raw).encode(), headers=headers)
            op = "/start " + tokens["a"]
            assert post(op, forged=True).status_code == 403
            assert post(op, foreign_account=True).status_code == 403
            assert not actions
            post(op, actor="399", group=True)
            # Unverified historic identity must not grant a later private recipient binding.
            assert post(op, actor="399").status_code != 200
            assert not sent and not facts("sales_pipeline@v1")
            assert post(op, actor="100").status_code == 200 and "сотрудником" in sent[-1]["text"]
            assert post(op, business="b").status_code == 200 and "недействительна" in sent[-1]["text"]
            assert not facts("sales_pipeline@v1", "b")
            assert post(op).status_code == 200, (actions[-1], sent)
            open_seq = seq
            card = sent[-1]
            assert (card["channel"], card["business_id"], card["user_id"]) == (channel, "a", "300")
            assert "ONLY-a" in card["text"] and "ONLY-b" not in card["text"] and card["reply_markup"] is None
            assert card["track_payload"]["_provider_native"]["provider_account_id"] == account
            choice = re.search(r"bk:ref:[a-f0-9]{12}:[a-f0-9]{20}", card["text"]).group()
            assert pt.verified_referral_counts(facts("bookings@v1"), partner_ids["a"]) == (1, 1, 0)
            before = len(sent)
            assert post(op, repeat=open_seq).status_code == 200 and len(sent) == before
            assert post(op).status_code == 200 and choice in sent[-1]["text"]
            assert post(choice, actor="301").status_code == 200 and "Сначала" in sent[-1]["text"]
            assert post(choice, business="b").status_code == 200 and "недействительна" in sent[-1]["text"]
            assert post(choice).status_code == 200 and "Вы записаны" in sent[-1]["text"]
            receipt = sent[-1]
            assert receipt["track_payload"]["_provider_booking_notice"]["customer_id"] == f"{channel}:{account}:300"
            assert pt.verified_referral_counts(facts("bookings@v1"), partner_ids["a"]) == (1, 1, 1)
            assert post(choice).status_code == 200 and "недоступна" in sent[-1]["text"]
            # Existing native booking cabinet recognises the exact same scoped owner.
            assert post("/my_bookings").status_code == 200 and "ONLY-a" in sent[-1]["text"]
            # Canonical adapter emits the scoped recipient and guarded booking notice, no provider call.
            captured = {}
            class Service:
                provider_registry = provider_map()
                def execute_queued_provider_sync(self, **kwargs):
                    captured.update(kwargs)
                    return {"dispatch": {"queued": False, "status": "approval_required", "approval_id": "fixture"}}
            out = OutboundMessage(**{k: receipt[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
            _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(out))
            payload = captured["payload"]
            context = captured["approval_completion_context"]["booking_notice"]
            booking_delivery.validate_approved_reminder(store, "t", "a", provider.provider_key, payload, context, notice=True)
            with pytest.raises(RuntimeError):
                booking_delivery.validate_approved_reminder(store, "t", "b", provider.provider_key, payload, context, notice=True)
            transport = build_live_http_transports(vault, bind_live_network=False)[provider.provider_key]
            prepared = transport.execute(provider=provider, tenant_id="t", business_id="a", operation="message_send", payload=payload)
            assert prepared["_prepared_only"]
            assert payload["peer_id" if channel == "vk" else "user_id"] == "300"
            if channel == "vk":
                assert prepared["request"]["form_body"]["peer_id"] == "300"
                assert "Вы записаны" in prepared["request"]["form_body"]["message"]
            else:
                assert "Вы записаны" in prepared["request"]["json_body"]["text"]
            assert post("/cancel_booking 1").status_code == 200
            with pytest.raises(RuntimeError):
                booking_delivery.validate_approved_reminder(store, "t", "a", provider.provider_key, payload, context, notice=True)
        visit, = [f for f in facts("bookings@v1") if f["step"] == "partner_referral_opened"]
        if canonical_ingress:
            lead, = [lead for lead in leads.list_for_business(tenant_id="t",business_id="a") if lead.customer_id==visit["crm_customer_id"]]
            assert lead.channel==channel and visit["crm_lead_id"]==lead.lead_id
            assert not [f for f in facts("sales_pipeline@v1") if f["step"]=="lead_inbound"]
            assert next(f for f in facts("bookings@v1") if f["step"]=="booked")["crm_lead_id"]==lead.lead_id
        else:
            lead, = [f for f in facts("sales_pipeline@v1") if f["step"] == "lead_inbound"]
            assert lead["customer_id"] == visit["crm_customer_id"] and lead["source"] == channel
        assert crm.active_identity_owner(store, tenant_id="t", business_id="a", channel=channel,
            external_subject="300", provider_account_id=account) == visit["crm_customer_id"]
        assert bk.replay(facts("bookings@v1", "b"))["same"].status == "open"
