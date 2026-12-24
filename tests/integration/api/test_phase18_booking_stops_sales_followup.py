"""ClientPlatform booking-outcome stop: authenticated messenger -> CRM -> approval/queue -> guarded wire."""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_catalog import provider_map
from application.business_flows import bookings as bk
from application.business_flows import followup_execution
from application.business_flows import sales as sl
from application.business_flows.projection import flow_payloads
from application.decision_runtime.flow import build_payload
from application.organization.registry import OrganizationRegistry
from core.events.log import EventLog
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
from runtime.business_autonomy import provider_http_live_clients as http
from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
from runtime.business_autonomy.provider_live_sync_runtime import ProviderLiveSyncRuntime
from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_sales_pipeline
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import MultiChannelEffectsBridge
from runtime.messaging.inbound_message import InboundMessage
from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
from runtime.messaging.outbound_message import build_outbound_message
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from runtime.queue.job_contract import JobState
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault

HOUR = 3_600_000
T0 = int(datetime(2027, 2, 1, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")).timestamp() * 1000)


@pytest.mark.parametrize("source", ["vk", "max"])
@pytest.mark.parametrize("disposition", [
    "before_plan", "planned", "approval_pending", "queued", "conversion_at_wire", "cancel_fact_failure", "booking_read_failure", "foreign_business", "same_numeric_other_customer",
])
def test_booking_conversion_stops_cross_channel_followup(source, disposition, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-phase18-booking-followup")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    clock = {"ms": T0}
    monkeypatch.setattr(followup_execution.time, "time", lambda: clock["ms"] / 1000)

    claims, vault = InMemoryIdempotencyStore(), InMemorySecretVault()
    providers = provider_map()
    other = "max" if source == "vk" else "vk"
    accounts = {"vk": "123456", "max": "987654"}
    source_user, booking_user = "78", "88" if disposition != "same_numeric_other_customer" else "78"
    lead_provider = providers[source + "_messaging"]
    for business in ("a", "b"):
        for channel in (source, other):
            provider = providers[channel + "_messaging"]
            for name, value in (("webhook_secret", "provider-secret"), ("access_token", "test-token"),
                               ("group_id" if channel == "vk" else "bot_id", accounts[channel])):
                vault.seed_plaintext(ref=SecretRef(tenant_id="t", scope=business, connector_id=provider.connector_id,
                    secret_name=f"{provider.connector_id}.{name}"), plaintext=value)

    def dt(ms):
        return datetime.fromtimestamp(ms / 1000, ZoneInfo("Europe/Moscow")).strftime("%Y-%m-%d %H:%M")

    db = str(tmp_path / "ledger.db")
    with SqliteEventStore(db) as store:
        orgs = OrganizationRegistry(event_store=store, idempotency_store=claims)
        for business in ("a", "b"):
            orgs.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key="org-" + business)

        customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        owner = customers.ensure_customer_identity(tenant_id="t", business_id="a", channel=source, external_subject=source_user,
                                                   provider_account_id=accounts[source]).customer.customer_id
        if disposition == "same_numeric_other_customer":
            unrelated = customers.ensure_customer_identity(tenant_id="t", business_id="a", channel=other,
                external_subject=booking_user, provider_account_id=accounts[other]).customer.customer_id
            assert unrelated != owner
        else:
            customers.attach_identity(tenant_id="t", business_id="a", customer_id=owner, channel=other, external_subject=booking_user)

        def facts(event_type, business="a"):
            return flow_payloads(store, tenant_id="t", event_type=event_type, business_id=business)

        def current():
            return next(iter(sl.replay(facts("sales_pipeline@v1")).leads.values()))

        captured, calls, archived, enqueued, requested, sent = [], [], {}, [], [], []
        approvals = InMemoryApprovalStore()
        workflow = ApprovalWorkflow(store=approvals)
        guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
            approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()), approval_workflow=workflow),
            approval_store=approvals)
        wire = '{"response":777}' if source == "vk" else '{"message":{"body":{"mid":"mid.777"}}}'
        def request(**kw):
            calls.append(kw)
            return SimpleNamespace(status=200, text=wire, headers={}, error_kind=None)
        monkeypatch.setattr(http, "_sync_request", request)
        def consume(**kwargs):
            if disposition == "conversion_at_wire":
                book()
            return SimpleNamespace(allowed=True, requested_calls=1, remaining=99, reason="synthetic", retry_after_seconds=0)
        runtime = ProviderLiveSyncRuntime(vault, connector_quota_guard=SimpleNamespace(consume=consume), transports={lead_provider.provider_key: http.VendorHttpLiveTransport(
            vault, lead_provider.provider_key, bind_live_network=True)}, write_guard=guard, customer_event_store=store)
        jobs = SqliteJobStore(tmp_path / "jobs.db")
        queue = ProviderQueueExecutionRuntime(vault, runtime, store=jobs, write_guard=guard, customer_event_store=store)
        class Service:
            provider_registry = providers
            def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
                captured.append(kwargs)
                result = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kwargs)
                if result.queued:
                    enqueued.append(result.job_id)
                return {"dispatch": vars(result)}
        bridge = MultiChannelEffectsBridge()
        bridge._dispatcher.register_adapter(source, _NativeProviderQueueAdapter(source, service_factory=Service))

        class Effects:
            def track_event(self, **kw):
                if disposition == "cancel_fact_failure" and kw["payload"].get("step") == "followup_cancelled":
                    raise RuntimeError("synthetic event write interruption")
                EventLog(store, tenant="t").emit(**kw, source="tracking", timestamp_ms=clock["ms"])
                return {"ok": True}
            def send_message(self, **kw):
                sent.append(kw)
                if kw.get("track_event_type"):
                    self.track_event(decision_id=kw["decision_id"], correlation_id=kw["correlation_id"], user_id=kw["user_id"],
                         event_type=kw["track_event_type"], payload=kw["track_payload"])
                if (kw.get("track_payload") or {}).get("_sales_followup"):
                    msg = build_outbound_message(**{k: v for k, v in kw.items() if k != "channel_policy"},
                                                 reply_markup=None, callback_query_id=None, track_event_type=None, priority="normal", critical=True)
                    result = bridge.send(msg)
                    assert result.mode == "approval_required", result
                    requested.append(result.detail["approval_id"])
                    return {"ok": False, "meta": {"mode": result.mode, "delivery_key": msg.delivery_key, **result.detail}}
                return {"ok": True, "router_evidence": {"source": "synthetic", "message_id": len(sent)}}

        class Core:
            def issue(self, state):
                action = UnifiedTelegramPolicyV3(admin_user_ids=("100",)).propose(state)
                assert action.action in {"bookings@v1", "sales_pipeline@v1"}, action
                _, payload = build_payload(state=state, out=action, pinned_world_model_meta={}, tenant_id="t",
                                           product_id=None, domain=None, product_version=None, actor_id=state.user_id)
                envelope = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-" + state.transport_message_id,
                        correlation_id=state.correlation_id or "test", action=action.action, payload=payload))
                archived[envelope.decision.decision_id] = envelope
                return envelope

        class Executor:
            def execute(self, envelope):
                payload = {"tenant_id": "t", **envelope.decision.payload}
                if envelope.decision.action == "bookings@v1":
                    return handle_bookings(payload, Effects(), envelope, event_store=store, now_ms=clock["ms"])
                return handle_sales_pipeline(payload, Effects(), envelope, event_store=store, now_ms=clock["ms"],
                                             lead_idempotency_path=tmp_path / "followups.jsonl")

        core, executor = Core(), Executor()
        seq = 0

        def telegram(text, user="100", business="a"):
            nonlocal seq
            seq += 1
            state = map_inbound_to_world_state(InboundMessage(tenant_id="t", user_id=user, channel="telegram", text=text,
                transport_message_id=f"tg:{seq}", metadata={"chat_id": user}, verified_business_id=business, verified_provider_account_id="1001"))
            return executor.execute(core.issue(state))

        booking_business = "b" if disposition == "foreign_business" else "a"
        assert telegram(f"/add_slot {dt(T0+6*HOUR)} 60 Встреча", business=booking_business)["ok"]

        service = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
            replay_guard=ProviderWebhookReplayGuard(claims), customer_registry=customers,
            inbound_processor=ProviderWebhookInboundProcessor(decision_core=core, executor=executor))

        class Handler:
            def ingest_provider_webhook(self, *, payload):
                raw = payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode()
                provider = providers[payload["provider_key"]]
                result = service.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                    body=raw, headers=payload["headers"], event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
                return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": service.transport_ack_safe(result),
                        "response_body": service.webhook_runtime.response_body(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"], body=raw)}

        router, app = APIRouter(), FastAPI()
        register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
        app.include_router(router)
        with TestClient(app, raise_server_exceptions=False) as client:
            def post(channel, user, text, business="a", secret="provider-secret"):
                nonlocal seq
                seq += 1
                account = accounts[channel]
                body = ({"type": "message_new", "group_id": int(account), "object": {"message": {
                            "from_id": int(user), "peer_id": int(user), "text": text, "id": seq}}}
                        if channel == "vk" else {"update_type": "message_created", "message": {
                            "sender": {"user_id": int(user), "is_bot": False},
                            "recipient": {"chat_id": int(user)+1600, "chat_type": "dialog", "user_id": int(account)},
                            "body": {"mid": f"max-{seq}", "text": text}}})
                return client.post(f"/providers/webhook/t/{business}/{channel}_messaging", content=json.dumps(body).encode(),
                                   headers={"X-BusinessAIOS-Webhook-Secret": secret})
            assert post(source, source_user, "Хочу записаться", secret="wrong").status_code == 403
            assert not facts("sales_pipeline@v1")
            lead_response = post(source, source_user, "Хочу записаться")
            assert lead_response.status_code == 200, lead_response.text
            assert current().source == source and current().customer_id == source_user and current().provider_account_id == accounts[source]
            assert not requested and not calls

            def book():
                clock["ms"] += 1000
                response = post(other, booking_user, "/book 1", business=booking_business)
                assert response.status_code == 200, (response.text, sent)
                slot, = bk.replay(facts("bookings@v1", booking_business)).values()
                assert slot.status == "booked" and slot.customer_id == f"{other}:{accounts[other]}:{booking_user}"
                assert any("Вы записаны" in m["text"] for m in sent if m.get("channel") == other)
                return slot

            if disposition == "before_plan":
                book()
                telegram("/lead_followup 1 | 1 | Напоминаю о записи")
                assert not current().followup_id and "Клиент уже записался" in sent[-1]["text"]
                assert not requested and not calls
                return

            telegram("/lead_followup 1 | 1 | Напоминаю о записи")
            assert current().followup_id and "запланировано" in sent[-1]["text"]
            plan = current().followup_id
            clock["ms"] += 2*HOUR
            if disposition == "planned":
                book()
                assert not current().followup_id
                assert any(p.get("step") == "followup_cancelled" and p.get("reason") == "booking" and p.get("followup_id") == plan for p in facts("sales_pipeline@v1"))
                assert post(other, booking_user, "/cancel_booking 1").status_code == 200
                telegram("/lead_followup 1 | 1 | Старое предложение")
                assert not current().followup_id and "Клиент уже записался" in sent[-1]["text"]
                telegram("/send_followups")
                assert not requested and not calls
                return

            if disposition in {"foreign_business", "same_numeric_other_customer"}:
                book()
                assert current().followup_id == plan

            telegram("/send_followups")
            assert requested, (sent[-3:], facts("sales_pipeline@v1"))
            approval, = requested
            assert current().followup_pending_id == plan and not calls
            workflow.evaluate(ApprovalDecision(approval_id=approval, tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
                                              outcome=ApprovalOutcome.APPROVE, rationale="synthetic follow-up"))
            api = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=store,
                decision_loader=lambda **kw: archived[kw["decision_id"]], approval_store_factory=lambda: approvals)

            def resume():
                return api.resume_approved_message(tenant_id="t", approval_id=approval)

            if disposition in {"approval_pending", "cancel_fact_failure"}:
                book()
                if disposition == "cancel_fact_failure":
                    assert current().followup_id == plan  # simulated crash after booking; guard still rechecks canonical evidence
                else:
                    assert not current().followup_id
                assert current().followup_pending_id == plan
                with pytest.raises(RuntimeError, match="sales_followup_no_longer_eligible"):
                    resume()
                assert not calls and not enqueued
                return

            assert resume()["business_id"] == "a"
            job, = enqueued
            if disposition == "queued":
                book()
                assert current().followup_pending_id == plan and not current().followup_id
            elif disposition == "booking_read_failure":
                original = store.iter_events
                def unavailable(**kw):
                    if kw.get("event_type") == "bookings@v1":
                        raise RuntimeError("synthetic booking authority unavailable")
                    return original(**kw)
                monkeypatch.setattr(store, "iter_events", unavailable)
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job)
            if disposition in {"foreign_business", "same_numeric_other_customer"}:
                assert len(calls) == 1 and jobs.get(tenant_id="t", job_id=job).state == JobState.SUCCEEDED
                call = calls[0]
                assert call["method"] == "POST"
                if source == "vk":
                    assert urlsplit(call["url"]).path == "/method/messages.send"
                    data = parse_qs(call["body"].decode())
                    assert data["peer_id"] == [source_user] and data["message"] == ["Напоминаю о записи"]
                else:
                    assert urlsplit(call["url"]).path == "/messages"
                    assert parse_qs(urlsplit(call["url"]).query)["chat_id"] == [str(int(source_user)+1600)]
                    assert json.loads(call["body"]) == {"text": "Напоминаю о записи"}
            else:
                assert not calls and jobs.get(tenant_id="t", job_id=job).state != JobState.SUCCEEDED
