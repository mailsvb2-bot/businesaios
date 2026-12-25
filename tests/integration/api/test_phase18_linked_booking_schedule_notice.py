"""ClientPlatform booking link -> scoped native schedule update -> approval -> queue -> wire."""
from __future__ import annotations

import json
import re
import time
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
from application.business_flows import event_channels as ec
from application.business_flows.projection import flow_payloads
from application.organization.registry import OrganizationRegistry
from core.events.log import EventLog
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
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
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import MultiChannelEffectsBridge
from runtime.messaging.inbound_message import InboundMessage
from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
from runtime.messaging.outbound_message import OutboundMessage
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from runtime.queue.job_contract import JobState
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault


@pytest.mark.parametrize("channel", ["vk", "max"])
@pytest.mark.parametrize("change_kind", ["reschedule", "edit"])
@pytest.mark.parametrize("disposition", ["current", "revoked_before_approval", "revoked_after_queue", "moved_after_queue", "cancel_rebook", "account_rotated"])
def test_scoped_verified_link_receives_current_schedule_change(channel, change_kind, disposition, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-phase18-linked-schedule-signing")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    now = int(time.time() * 1000)
    claims, vault = InMemoryIdempotencyStore(), InMemorySecretVault()
    provider = provider_map()[channel + "_messaging"]
    account, address = "123456", "78"
    route = f"{channel}:{account}:{address}"
    for business in ("a", "b"):
        for name, value in (("webhook_secret", "provider-secret"), ("access_token", "test-token"),
                           ("group_id" if channel == "vk" else "bot_id", account)):
            vault.seed_plaintext(ref=SecretRef(tenant_id="t", scope=business, connector_id=provider.connector_id,
                secret_name=f"{provider.connector_id}.{name}"), plaintext=value)

    def dt(ms):
        return datetime.fromtimestamp(ms / 1000, ZoneInfo("Europe/Moscow")).strftime("%Y-%m-%d %H:%M")

    db = str(tmp_path / "ledger.db")
    with SqliteEventStore(db) as store:
        orgs = OrganizationRegistry(event_store=store, idempotency_store=claims)
        for business in ("a", "b"):
            orgs.create(tenant_id="t", business_id=business, organization_id=business, name=business, idempotency_key="org-" + business)

        def facts(business="a"):
            return flow_payloads(store, tenant_id="t", event_type="bookings@v1", business_id=business)

        captured, calls, archived, enqueued, requested, sent = [], [], {}, [], [], []
        approvals = InMemoryApprovalStore()
        workflow = ApprovalWorkflow(store=approvals)
        guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
            approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()), approval_workflow=workflow),
            approval_store=approvals)
        wire = '{"response":777}' if channel == "vk" else '{"message":{"body":{"mid":"mid.777"}}}'
        def request(**kw):
            calls.append(kw)
            return SimpleNamespace(status=200, text=wire, headers={}, error_kind=None)
        monkeypatch.setattr(http, "_sync_request", request)
        runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: http.VendorHttpLiveTransport(
            vault, provider.provider_key, bind_live_network=True)}, write_guard=guard, customer_event_store=store)
        jobs = SqliteJobStore(tmp_path / "jobs.db")
        queue = ProviderQueueExecutionRuntime(vault, runtime, store=jobs, write_guard=guard, customer_event_store=store)
        class Service:
            provider_registry = provider_map()
            def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
                captured.append(kwargs)
                result = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kwargs)
                if result.queued:
                    enqueued.append(result.job_id)
                return {"dispatch": vars(result)}
        bridge = MultiChannelEffectsBridge()
        bridge._dispatcher.register_adapter(channel, _NativeProviderQueueAdapter(channel, service_factory=Service))

        class Effects:
            def track_event(self, **kw):
                EventLog(store, tenant="t").emit(**kw, source="tracking", timestamp_ms=now)
                return {"ok": True}
            def send_message(self, **kw):
                sent.append(kw)
                # Synthetic immediate receipt for the primary Telegram route and for
                # verification confirmations. Schedule notices alone go through
                # the existing native approval/queue transport for this test.
                if kw.get("track_event_type"):
                    self.track_event(decision_id=kw["decision_id"], correlation_id=kw["correlation_id"], user_id=kw["user_id"],
                         event_type=kw["track_event_type"], payload=kw["track_payload"])
                if (kw.get("track_payload") or {}).get("_provider_booking_notice") and kw.get("channel") == channel:
                    msg = OutboundMessage(**{k: v for k, v in kw.items() if k != "channel_policy"})
                    result = bridge.send(msg)
                    assert result.mode == "approval_required", result
                    requested.append(result.detail["approval_id"])
                    return {"ok": False, "meta": {"mode": result.mode, **result.detail}}
                return {"ok": True, "router_evidence": {"source": "synthetic", "message_id": len(sent)}}

        class Core:
            def issue(self, state):
                action = UnifiedTelegramPolicyV3(admin_user_ids=("100",)).propose(state)
                assert action.action == "bookings@v1", action
                env = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-" + state.transport_message_id,
                        correlation_id=state.correlation_id or "test", action=action.action, payload=action.payload))
                archived[env.decision.decision_id] = env
                return env

        class Executor:
            def execute(self, envelope):
                result = handle_bookings({"tenant_id": "t", **envelope.decision.payload}, Effects(), envelope, event_store=store, now_ms=now)
                # A cross-business /start token is a valid request with a refused result.
                return result

        core, executor = Core(), Executor()
        seq = 0

        def telegram(text, user="100", business="a"):
            nonlocal seq
            seq += 1
            state = map_inbound_to_world_state(InboundMessage(tenant_id="t", user_id=user, channel="telegram", text=text,
                transport_message_id=f"tg:{seq}", metadata={"chat_id": user}, verified_business_id=business, verified_provider_account_id="1001"))
            return executor.execute(core.issue(state))

        assert telegram(f"/add_slot {dt(now+4*3600000)} 60 Встреча")["ok"]
        assert telegram("/book 1", user="77")["ok"]
        assert telegram("/link_channels 1", user="77")["ok"]
        tokens = dict(re.findall(r"(\w+): /start ecv_(\S+)", sent[-1]["text"]))
        assert set(tokens) == {"telegram", "vk", "max"}
        token = tokens[channel]

        service = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
            replay_guard=ProviderWebhookReplayGuard(claims),
            inbound_processor=ProviderWebhookInboundProcessor(decision_core=core, executor=executor))

        class Handler:
            def ingest_provider_webhook(self, *, payload):
                raw = payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode()
                result = service.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                    body=raw, headers=payload["headers"], event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
                return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": service.transport_ack_safe(result),
                        "response_body": service.webhook_runtime.response_body(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"], body=raw)}

        router, app = APIRouter(), FastAPI()
        register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
        app.include_router(router)
        with TestClient(app, raise_server_exceptions=False) as client:
            def post(business="a", signing="provider-secret", account_id=account):
                nonlocal seq
                seq += 1
                text = "/start ecv_" + token
                body = ({"type": "message_new", "group_id": int(account_id), "object": {"message": {
                            "from_id": int(address), "peer_id": int(address), "text": text, "id": seq}}}
                        if channel == "vk" else {"update_type": "message_created", "message": {
                            "sender": {"user_id": int(address), "is_bot": False},
                            "recipient": {"chat_id": 700, "chat_type": "dialog", "user_id": int(account_id)},
                            "body": {"mid": f"max-{seq}", "text": text}}})
                return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=json.dumps(body).encode(),
                                   headers={"X-BusinessAIOS-Webhook-Secret": signing})
            assert post(signing="wrong").status_code == 403
            assert post(account_id="999").status_code == 403
            assert not ec.channels(facts())
            foreign = post(business="b")
            assert foreign.status_code == 200 and not ec.channels(facts("b"))
            assert "Не получилось" in sent[-1]["text"], (foreign.text, sent)
            assert post().status_code == 200
            assert "подтверждён" in sent[-1]["text"]
            slot, = bk.replay(facts()).values()
            assert ec.channels(facts()) == {(slot.slot_id, "77", channel): route}

        assert not requested and not calls
        if change_kind == "reschedule":
            telegram(f"/reschedule_slot 1 {dt(now+7*3600000)}")
            assert "Время изменено" in next(m["text"] for m in sent if m.get("channel") == channel and (m.get("track_payload") or {}).get("_provider_booking_notice"))
        else:
            telegram("/edit_slot 1 90 Новые условия")
        # Primary Telegram synthetic acceptance plus one additional native approval pending.
        assert "Уведомления подтверждены провайдером: 1 из 2." in sent[-1]["text"]
        approval, = requested
        record = approvals.get(approval).request.metadata
        context = record["approval_completion_context"]["booking_notice"]
        assert context == {"step": "slot_rescheduled" if change_kind == "reschedule" else "slot_edited", "slot_id": slot.slot_id,
                           "customer_id": "77", "revision": 2, "recipient": address}
        payload = record["approval_resume_context"]["payload"]
        coordinate = "peer_id" if channel == "vk" else "user_id"
        assert payload["provider_account_id"] == account and payload[coordinate] == address
        assert not calls and not enqueued
        workflow.evaluate(ApprovalDecision(approval_id=approval, tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
                                          outcome=ApprovalOutcome.APPROVE, rationale="synthetic schedule notification"))
        api = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=store,
            decision_loader=lambda **kw: archived[kw["decision_id"]], approval_store_factory=lambda: approvals)

        def revoke():
            Effects().track_event(event_type="bookings@v1", user_id="77", decision_id="revoke", correlation_id="test",
                payload={"tenant_id": "t", "business_id": "a", "step": "channel_revoked", "slot_id": slot.slot_id,
                         "customer_id": "77", "platform": channel})
        if disposition == "revoked_before_approval":
            revoke()
            with pytest.raises(RuntimeError, match="booking_notice_no_longer_eligible"):
                api.resume_approved_message(tenant_id="t", approval_id=approval)
            assert not calls and not enqueued
            return
        assert api.resume_approved_message(tenant_id="t", approval_id=approval)["business_id"] == "a"
        job, = enqueued
        if disposition == "revoked_after_queue":
            revoke()
        elif disposition == "moved_after_queue":
            current = bk.replay(facts())[slot.slot_id]
            Effects().track_event(event_type="bookings@v1", user_id="100", decision_id="move2", correlation_id="test",
                payload={"tenant_id": "t", "business_id": "a", **bk.reschedule_fact(current, current.starts_at_ms + 3600000, now_ms=now)})
        elif disposition == "account_rotated":
            field = "group_id" if channel == "vk" else "bot_id"
            vault.seed_plaintext(ref=SecretRef(tenant_id="t", scope="a", connector_id=provider.connector_id,
                secret_name=f"{provider.connector_id}.{field}"), plaintext="999")
        elif disposition == "cancel_rebook":
            telegram("/cancel_booking 1", user="77")
            telegram("/book 1", user="77")
        queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job)
        if disposition == "current":
            assert len(calls) == 1 and jobs.get(tenant_id="t", job_id=job).state == JobState.SUCCEEDED
            actual = calls[0]
            assert actual["method"] == "POST"
            if channel == "vk":
                form = parse_qs(actual["body"].decode())
                assert form["peer_id"] == [address] and form["message"] == [payload["message"]]
                assert int(form["random_id"][0]) > 0 and "provider_account_id" not in form
            else:
                params = parse_qs(urlsplit(actual["url"]).query)
                assert params["user_id"] == [address] and "chat_id" not in params
                assert json.loads(actual["body"]) == {"text": payload["text"]}
            api.resume_approved_message(tenant_id="t", approval_id=approval)
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job)
            assert len(calls) == 1
        else:
            assert not calls and jobs.get(tenant_id="t", job_id=job).state != JobState.SUCCEEDED
