"""Authenticated native cabinet requests with real CRM/order/invoice read and guarded synthetic wire."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_catalog import provider_map
from application.decision_runtime.flow import build_payload
from core.offers.offer_catalog_resolver import OfferCatalogResolver
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from crm.customer_registry import CustomerRegistry
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from execution.approval_execution_gate import ApprovalExecutionGate
from execution.approval_policy_engine import ApprovalPolicyEngine
from governance.approval_contract import ApprovalDecision, ApprovalOutcome
from governance.approval_store import InMemoryApprovalStore
from governance.approval_workflow import ApprovalWorkflow
from governance.change_control_policy import ChangeControlPolicy
from governance.rbac_contract import RoleId
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.provider_http_live_clients import build_live_http_transports
from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
from runtime.business_autonomy.provider_live_sync_runtime import ProviderLiveSyncRuntime
from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.executor_api_support import build_canonical_program_commerce
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import _bind_native_provider_context
from runtime.messaging.outbound_message import OutboundMessage
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault
from tests.integration.api.test_phase18_paid_program_commercial_journey import Catalog
from tests.unit.p5.test_p5_5_business_role_bindings import Effects, _store

SCOPE = {"tenant_id": "t", "business_id": "b1"}


@pytest.mark.parametrize("channel", ["telegram", "vk", "max"])
@pytest.mark.parametrize("schedule_room", [False, True])
def test_customer_native_order_cabinet(channel, schedule_room, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-cabinet-signing")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BUSINESAIOS_SECRET_VAULT_BACKEND", "memory")
    monkeypatch.setattr(OfferCatalogResolver, "resolve", lambda _self, **kw: Catalog().resolve(**kw))
    store, claims, vault = _store("b1", "b2"), InMemoryIdempotencyStore(), InMemorySecretVault()
    provider = provider_map()["telegram_bot" if channel == "telegram" else channel + "_messaging"]
    account, actor = "123456", "78"
    secret_fields = {"webhook_secret": "fixture-secret", "access_token": "test-token",
                     {"telegram": "bot_token", "vk": "group_id", "max": "bot_id"}[channel]: account + ":test-token" if channel == "telegram" else account}
    for business in ("b1", "b2"):
        for name, value in secret_fields.items():
            vault.seed_plaintext(ref=SecretRef(tenant_id="t", scope=business, connector_id=provider.connector_id,
                secret_name=f"{provider.connector_id}.{name}"), plaintext=value)
    customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
    fx, archived = Effects(store if schedule_room else None), {}
    if schedule_room:
        from tests.integration.api.test_phase18_webinar_participant_journey import (
            create_webinar,
            owner_access,
            owner_commands,
        )

        monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
        owner_access(store, "t", "b1", True)
        owner_route = owner_commands(store, claims, "t", "b1")
        event = create_webinar(owner_route, store, "t", "b1")
        def project(**kw):
            identity = customers.ensure_customer_identity(tenant_id=kw["tenant_id"], business_id=kw["business_id"],
                channel=kw["channel"], external_subject=kw["external_subject"])
            return {"ok": True, "customer_id": identity.customer.customer_id}
        fx.ensure_customer_identity = project

    class Core:
        def issue(self, state):
            action = UnifiedTelegramPolicyV3(admin_user_ids=("100",)).propose(state)
            _, payload = build_payload(state=state, out=action, pinned_world_model_meta={}, tenant_id="t",
                product_id=None, domain=None, product_version=None, actor_id=state.user_id)
            env = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-" + state.transport_message_id,
                correlation_id=state.correlation_id or "test", action=action.action, payload=payload))
            archived[env.decision.decision_id] = env
            return env

    class Executor:
        def execute(self, env):
            if schedule_room:
                from runtime.handler_impl.domains.business_flow_ops import handle_event_series
                assert env.decision.action == "event_series@v1"
                return handle_event_series({"tenant_id": "t", **env.decision.payload}, fx, env, event_store=store)
            assert env.decision.action == "bookings@v1"
            return handle_bookings({"tenant_id": "t", **env.decision.payload}, fx, env,
                event_store=store, organization_idempotency_path=tmp_path / "idempotency.jsonl")

    ingress = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
        replay_guard=ProviderWebhookReplayGuard(claims), customer_registry=customers,
        inbound_processor=ProviderWebhookInboundProcessor(decision_core=Core(), executor=Executor()))

    class Handler:
        def ingest_provider_webhook(self, *, payload):
            result = ingress.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode(),
                headers=payload["headers"], event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
            return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": ingress.transport_ack_safe(result),
                    "response_body": ingress.webhook_runtime.response_body(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"], body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode())}

    router, app = APIRouter(), FastAPI()
    register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
    app.include_router(router)
    with TestClient(app, raise_server_exceptions=False) as client:
        seq = 0

        def post(text, *, who=actor, business="b1", invalid=False, wrong=False):
            nonlocal seq
            seq += 1
            if channel == "vk":
                data = {"type": "message_new", "group_id": int(account) + wrong,
                        "object": {"message": {"from_id": int(who), "peer_id": int(who), "id": seq, "text": text}}}
            elif channel == "max":
                data = {"update_type": "message_created", "message": {"sender": {"user_id": int(who), "is_bot": False},
                        "recipient": {"chat_id": int(who)+1000, "chat_type": "dialog", "user_id": int(account) + wrong},
                        "body": {"mid": f"max-{seq}", "text": text}}}
            else:
                data = {"update_id": seq, "message": {"message_id": seq, "from": {"id": int(who)},
                        "chat": {"id": int(who), "type": "private"}, "text": text}}
            header = "X-Telegram-Bot-Api-Secret-Token" if channel == "telegram" else "X-BusinessAIOS-Webhook-Secret"
            return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=json.dumps(data).encode(),
                headers={header: "wrong" if invalid else "fixture-secret"})

        if schedule_room:
            from application.business_flows import public_events as pe
            from application.business_flows.event_owner_flow import validate_approved_participant_room
            from application.business_flows.projection import flow_payloads

            signup = f"/event_register {event.slug} | Anna | anna@example.test"
            assert post(signup, invalid=True).status_code == 403
            assert not fx.sent
            assert post(signup).status_code == 200 and "Клиент привязан" in fx.sent[-1]["text"]
            cmd = f"/event_room {event.slug}"
            assert post(cmd).status_code == 200
            card = fx.sent[-1]
            assert "https://example.org/room" in card["text"] and card["track_payload"]["_event_participant_room"]["account"] == account
            customer = card["track_payload"]["_event_participant_room"]["customer_id"]
            assert post(cmd, who="79").status_code == post(cmd, business="b2").status_code == 200
            assert "https://example.org/room" not in fx.sent[-1]["text"]
        else:
            assert post("/my_orders", invalid=True).status_code == 403
            assert not fx.sent
            result = post("/my_orders")
            assert result.status_code == 200 and "Заказов пока нет" in fx.sent[-1]["text"], (result.text, fx.sent)
            customer = CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel,
                external_subject=actor, provider_account_id=account)
            assert customer
            programs, purchases, _, _, _ = build_canonical_program_commerce(event_store=store, idempotency_store=claims, canonical_customers=customers)
            program = programs.publish(**SCOPE, actor_id="owner", title="Моя покупка", access_mode="paid",
                idempotency_key="order-program", lessons=[{"title": "Скрытый материал", "content_kind": "text", "content_ref": "secret text"}])
            purchases.leads.create(**SCOPE, lead_id="lead-buyer", idempotency_key="lead-buyer", customer_id=customer,
                conversation_id="own-dialog", channel=channel)
            order = purchases.prepare_purchase(**SCOPE, lead_id="lead-buyer", customer_id=customer,
                program_id=program["id"], offer_id="course", idempotency_key="customer-order")
            from application.business_flows import catalog
            from application.commerce.phase18_commercial_order import priced_business_offering
            from runtime.messaging.conversation_registry import ConversationRegistry

            facts = [catalog.create_offering(catalog.replay([]), "individual | Моя услуга | Условия"),
                     dict(step="price_set", offering="Моя услуга", amount_minor=170000, currency="RUB")]
            for fact in facts:
                store.append(dict(tenant_id="t", event_type="business_admin@v1", type="business_admin@v1",
                                  user_id="owner", payload={**fact, **SCOPE}))
            quote = priced_business_offering(facts, **SCOPE, offering_id=facts[0]["offering_id"])
            conversation = ConversationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers).ensure_ingress(
                **SCOPE, customer_id=customer, channel=channel, route_ref="fixture-owned-dialog", contact_id=actor)
            purchases.leads.create(**SCOPE, lead_id="lead-service", idempotency_key="lead-service", customer_id=customer,
                conversation_id=conversation.conversation_id, channel=channel)
            service = purchases.prepare_purchase(**SCOPE, lead_id="lead-service", customer_id=customer,
                offering_id=quote["offering_id"], offer_fingerprint=quote["fingerprint"], idempotency_key="service-order")
            assert post("bk:orders:0").status_code == 200
            card = fx.sent[-1]
            assert "Моя покупка" in card["text"] and "ожидает оплаты" in card["text"], card
            assert "Моя услуга" in card["text"] and "оплата недоступна" in card["text"] and "1700,00" in card["text"]
            assert service.order_id not in card["text"]
            assert order.order_id not in card["text"] and "secret text" not in card["text"]

            # Actual authenticated native webhook remains readable when a
            # previously prepared paid-program order commits but invoice does not.
            from tests.api.test_exact_program_quote_journey import SyntheticCatalog
            purchases.offers = SyntheticCatalog()
            quote = purchases.priced_offer(**SCOPE, program_id=program["id"], offer_id="dual", currency="XTR")
            def interrupted(**_):
                raise RuntimeError("synthetic_invoice_interrupted")
            key = "native-program-invoice-interruption"
            with monkeypatch.context() as m:
                m.setattr(purchases.invoices, "create", interrupted)
                with pytest.raises(RuntimeError, match="synthetic_invoice_interrupted"):
                    purchases.prepare_purchase(**SCOPE, lead_id="lead-buyer", customer_id=customer,
                        program_id=program["id"], offer_id="dual", currency="XTR", offer_fingerprint=quote.fingerprint,
                        idempotency_key=key)
            incomplete_id, invoice_id = purchases._ids("t", "b1", key)
            assert post("/my_orders").status_code == 200
            assert "25 Stars" in fx.sent[-1]["text"] and "счёт ещё не подготовлен" in fx.sent[-1]["text"]
            assert incomplete_id not in fx.sent[-1]["text"] and invoice_id not in fx.sent[-1]["text"]
            restored = purchases.recover_order_invoice(**SCOPE, order_id=incomplete_id, scope_check=lambda: None)
            assert (restored.invoice_id, restored.total_minor, restored.currency, restored.paid_minor) == (invoice_id, 25, "XTR", 0)
            assert post("/my_orders").status_code == 200
            assert "25 Stars" in fx.sent[-1]["text"] and "счёт ещё не подготовлен" not in fx.sent[-1]["text"]
            assert len(purchases.orders.list_for_business(**SCOPE)) == len(purchases.invoices.list_for_business(**SCOPE)) == 3

            for attack in ({"who": "79"}, {"business": "b2"}):
                assert post("/my_orders", **attack).status_code == 200
                assert "Моя покупка" not in fx.sent[-1]["text"] and "Моя услуга" not in fx.sent[-1]["text"]
            if channel == "telegram":
                return  # Direct authenticated Telegram reply is already bound to the private sender.
            before = len(fx.sent)
            assert post("/my_orders", wrong=True).status_code >= 400
            assert len(fx.sent) == before

        approvals = InMemoryApprovalStore()
        workflow = ApprovalWorkflow(store=approvals)
        guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
            approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()), approval_workflow=workflow),
            approval_store=approvals)
        wire = []

        class Transport:
            def execute(self, **kw):
                wire.append(kw)
                return {"parsed_response": {"ok": True, "resource_id": "provider-fixture-ack"}}

        runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: Transport()}, write_guard=guard, customer_event_store=store)
        queue = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "jobs.db"),
            write_guard=guard, customer_event_store=store)
        captured = {}

        class Service:
            provider_registry = provider_map()

            def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
                captured.update(kwargs)
                result = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kwargs)
                return {"dispatch": vars(result)}

        out = OutboundMessage(**{k: card[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload", "reply_markup")})
        queued = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(out))
        assert not queued.ok and queued.mode == "approval_required", queued
        workflow.evaluate(ApprovalDecision(approval_id=queued.detail["approval_id"], tenant_id="t", actor_id="owner",
            role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="synthetic order response"))
        resume = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), approval_store_factory=lambda: approvals,
            decision_loader=lambda **kw: archived[kw["decision_id"]], customer_event_store=store)
        result = resume.resume_approved_message(tenant_id="t", approval_id=queued.detail["approval_id"])
        job = result["execution"]["dispatch"]["job_id"]
        if schedule_room:
            revision = card["track_payload"]["_event_participant_room"]["schedule_revision"]
            assert "сохранено" in owner_route(
                f"/event_session_set {event.slug} | {revision} | 1 | 2090-02-02 20:17 | 75 | https://example.org/rescheduled")
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job)
            assert not wire
            with pytest.raises(RuntimeError, match="event_participant_room_no_longer_eligible"):
                resume.resume_approved_message(tenant_id="t", approval_id=queued.detail["approval_id"])
            assert post(cmd).status_code == 200 and "https://example.org/rescheduled" in fx.sent[-1]["text"]
            fresh = fx.sent[-1]
            flagged = OutboundMessage(**{k: fresh[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload", "reply_markup")})
            approval = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(flagged))
            assert approval.mode == "approval_required"
            workflow.evaluate(ApprovalDecision(approval_id=approval.detail["approval_id"], tenant_id="t", actor_id="owner",
                role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="synthetic updated room"))
            resumed = resume.resume_approved_message(tenant_id="t", approval_id=approval.detail["approval_id"])
            validate_approved_participant_room(store, "t", "b1", provider.provider_key, captured["payload"],
                captured["approval_completion_context"]["event_participant_room"])
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=resumed["execution"]["dispatch"]["job_id"])
            assert len(wire) == 1 and "https://example.org/rescheduled" in str(wire[-1]["payload"])
            assert pe.replay(flow_payloads(store, tenant_id="t", event_type="event_series@v1")).events[event.event_id].schedule_revision == revision+1
            return
        queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job)
        assert len(wire) == 1
        payload = captured["payload"]
        request = build_live_http_transports(vault, bind_live_network=False)[provider.provider_key].execute(
            provider=provider, operation="message_send", **SCOPE, payload=payload)
        assert request["_prepared_only"] and "Моя покупка" in str(request)
        assert request.get("reason") != "provider_account_mismatch"
        customers.archive_customer(**SCOPE, customer_id=customer)
        with pytest.raises(RuntimeError, match="program_customer_reply_binding_invalid"):
            resume.resume_approved_message(tenant_id="t", approval_id=queued.detail["approval_id"])
