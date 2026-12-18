"""P1-23: VK/MAX full cycle — webhook → authenticity → recipient → customer →
decision → outbound → provider → receipt, on the real ingress and egress code.

Only the network and the DecisionCore gateway are stand-ins: the processor plays
the decision (returns one reply to the verified sender) and the provider HTTP
answer is a canned body in the provider's documented response shape.
"""

from __future__ import annotations

import json

import pytest

from application.business_autonomy.provider_catalog import provider_map
from application.lead.registry import LeadRegistry
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.provider_http_live_clients import VendorHttpLiveTransport
from runtime.business_autonomy.provider_inbound_webhook_service import ProviderInboundWebhookService
from runtime.business_autonomy.provider_response_parsers import ProviderResponseParsers
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.business_autonomy.provider_webhook_runtime import ProviderWebhookRuntime
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.messaging.outbound_message import OutboundMessage
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_contract import SecretRecord, SecretRef, SecretSource
from security.secret_vault import InMemorySecretVault

T, B, SECRET = "tenant-a", "biz-a", "bridge-secret-0123456789"


def _vault(provider_key: str, *, tenant_id: str = T) -> InMemorySecretVault:
    vault, provider = InMemorySecretVault(), provider_map()[provider_key]
    for name, value in (("webhook_secret", SECRET), ("access_token", "provider-token"),
                        ("group_id", "1"), ("bot_id", "100100")):
        ref = SecretRef(tenant_id=tenant_id, connector_id=provider.connector_id, scope=B,
                        secret_name=f"{provider.connector_id}.{name}")
        vault.put(SecretRecord(ref=ref, ciphertext=b"pending", source=SecretSource.CONNECTOR), plaintext=value.encode())
    return vault


class Decision:
    """Stand-in for the inbound DecisionCore gateway: one reply to the verified sender."""

    def __init__(self):
        self.handoffs = []

    def process(self, *, handoff):
        self.handoffs.append(handoff)
        return {"accepted": True, "decision_envelope": {"decision_id": f"dec-{len(self.handoffs)}"}}


class _OfflineTransport(VendorHttpLiveTransport):
    def _load_secrets(self, **kw):
        return {"access_token": "provider-token"}

    def _render_url(self, **kw):
        return "https://provider.example/send"

    def _build_headers(self, **kw):
        return {}


class ProviderService:
    """Queue + live transport with the network replaced by a canned provider answer."""

    def __init__(self, provider_key, answer):
        self.provider_registry = type("R", (), {"get": staticmethod(lambda key: provider_map()[key])})()
        self.provider_key, self.answer, self.requests = provider_key, answer, []

    def execute_queued_provider_sync(self, *, payload, **kwargs):
        transport = _OfflineTransport.__new__(_OfflineTransport)
        clean = {k: v for k, v in payload.items() if not k.startswith("_")}
        self.requests.append(transport._prepare_request(provider=provider_map()[self.provider_key], tenant_id=T,
                                                        business_id=B, operation="message_send", payload=clean, binding={}))
        parsed = ProviderResponseParsers().parse(provider=provider_map()[self.provider_key], operation="message_send",
                                                 response={"http_status": 200, "response_body": json.dumps(self.answer),
                                                           "response_headers": {}})
        return {"dispatch": {"queued": True, "job_id": "job-1"},
                "result": {"accepted": True, "status": "live_executed", "parsed_response": parsed}}


def _wired(provider_key):
    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    customers = CustomerRegistry(event_store=events, idempotency_store=claims, pii_vault=InMemorySecretVault())
    conversations = ConversationRegistry(event_store=events, idempotency_store=claims, customer_registry=customers)
    decision = Decision()
    service = ProviderInboundWebhookService(
        webhook_runtime=ProviderWebhookRuntime(_vault(provider_key)), replay_guard=ProviderWebhookReplayGuard(claims),
        customer_registry=customers, conversation_registry=conversations,
        message_registry=MessageRegistry(event_store=events, idempotency_store=claims),
        lead_registry=LeadRegistry(event_store=events, idempotency_store=claims), inbound_processor=decision)
    return service, decision, customers, events


CASES = {
    "vk_messaging": dict(
        channel="vk", topic="message_new", headers={},
        body=lambda secret: {"type": "message_new", "group_id": 1, "event_id": "vk-evt-1", "secret": secret,
                             "object": {"message": {"id": 77, "from_id": 700001, "peer_id": 700001, "text": "Сколько стоит?"}}},
        answer={"response": 4242}, recipient=("form_body", "peer_id")),
    "max_messaging": dict(
        channel="max", topic="message_created", headers=lambda secret: {"X-Max-Bot-Api-Secret": secret},
        body=lambda secret: {"update_type": "message_created", "timestamp": 1787259600000,
                             "message": {"sender": {"user_id": 778899, "name": "Анна"},
                                         "recipient": {"user_id": 100100, "chat_id": 778899, "chat_type": "dialog"},
                                         "body": {"mid": "mid.in.1", "text": "Сколько стоит?"}}},
        answer={"message": {"recipient": {"user_id": 778899}, "timestamp": 1,
                            "body": {"mid": "mid.out.1", "seq": 1, "text": "ok"}}},
        recipient=("url_or_body", "user_id")),
}


def _ingest(service, provider_key, secret):
    case = CASES[provider_key]
    headers = case["headers"](secret) if callable(case["headers"]) else case["headers"]
    return service.ingest(provider=provider_map()[provider_key], tenant_id=T, business_id=B, headers=headers,
                          body=json.dumps(case["body"](secret)).encode(), event_key="", topic=case["topic"],
                          owner_id="provider_admin")


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_full_cycle_from_signed_webhook_to_provider_receipt(provider_key):
    case = CASES[provider_key]
    service, decision, customers, _ = _wired(provider_key)
    result = _ingest(service, provider_key, SECRET)
    assert result.accepted and result.status == "accepted"
    assert service.transport_ack_safe(result)

    inbound = decision.handoffs[0]["inbound_message"]
    sender = str(inbound["user_id"])
    meta = inbound["metadata"]
    assert inbound["channel"] == case["channel"] and inbound["text"] == "Сколько стоит?"
    found = customers.find_by_identity(tenant_id=T, business_id=B, channel=case["channel"], external_subject=sender)
    assert found.customer.customer_id == meta["customer_id"] and meta["conversation_id"] and meta["lead_id"]

    provider = ProviderService(provider_key, case["answer"])
    reply = OutboundMessage(decision_id="dec-1", correlation_id=inbound["correlation_id"], tenant_id=T, business_id=B,
                            user_id=sender, channel=case["channel"], text="Цена 990 ₽",
                            track_payload={"_provider_native": {"business_id": B}})
    delivery = _NativeProviderQueueAdapter(case["channel"], service_factory=lambda: provider).send(reply)
    request = provider.requests[0]
    body = request.get("form_body") or request.get("json_body")
    if provider_key == "vk_messaging":
        assert body["peer_id"] == sender and body["message"] == "Цена 990 ₽"
    else:
        assert body == {"text": "Цена 990 ₽"}
    assert delivery.ok and delivery.mode == "accepted"
    assert delivery.external_id == {"vk_messaging": "4242", "max_messaging": "mid.out.1"}[provider_key]


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_forged_webhook_never_reaches_customer_or_decision(provider_key):
    service, decision, _, events = _wired(provider_key)
    result = _ingest(service, provider_key, "wrong-secret")
    assert result.status == "invalid_signature" and not result.accepted
    assert not decision.handoffs and not list(events)


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_provider_retry_does_not_decide_twice(provider_key):
    service, decision, _, _ = _wired(provider_key)
    first = _ingest(service, provider_key, SECRET)
    again = _ingest(service, provider_key, SECRET)
    assert first.status == "accepted" and again.status == "replayed"
    assert len(decision.handoffs) == 1 and service.transport_ack_safe(again)


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_signed_foreign_recipient_does_not_reach_decision(provider_key):
    service, decision, _, events = _wired(provider_key)
    case = CASES[provider_key]
    payload = case["body"](SECRET)
    if provider_key == "vk_messaging":
        payload["group_id"] = 99999
    else:
        payload["message"]["recipient"]["user_id"] = 99999
    headers = case["headers"](SECRET) if callable(case["headers"]) else case["headers"]
    result = service.ingest(provider=provider_map()[provider_key], tenant_id=T, business_id=B,
                            headers=headers, body=json.dumps(payload).encode(), event_key="",
                            topic=case["topic"], owner_id="provider_admin")
    assert result.status == "invalid_signature" and not result.accepted
    assert not decision.handoffs and not list(events)


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_verified_native_chat_dispatches_and_settles_one_followup(provider_key, flow, tmp_path):
    from dataclasses import replace
    from functools import partial
    from types import SimpleNamespace

    from core.actions.catalog import build_schema_registry
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.business_autonomy.provider_webhook_inbound_processor import ProviderWebhookInboundProcessor
    from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
    from tests.unit.telegram_p1a.test_p1_21_followup_confirmed_delivery import NOON, H, _provider_send, _state, _track

    case = CASES[provider_key]
    channel = case["channel"]
    service, _, _, _ = _wired(provider_key)
    captured = []

    class Core:
        def issue(self, state):
            captured.append(state)
            return SimpleNamespace(decision=SimpleNamespace(decision_id="d1", correlation_id="c1"))

    service = replace(service, inbound_processor=ProviderWebhookInboundProcessor(Core()))
    def ingest():
        body = case["body"](SECRET)
        if channel == "max":
            body["message"]["recipient"]["chat_id"] = 171717
        headers = case["headers"](SECRET) if callable(case["headers"]) else case["headers"]
        return service.ingest(provider=provider_map()[provider_key], tenant_id="t1", business_id=B,
                              headers=headers, body=json.dumps(body).encode(), event_key="", topic=case["topic"])

    # Use the same scoped vault as the real verifier; the FlowStore uses t1 by default.
    service = replace(service, webhook_runtime=ProviderWebhookRuntime(_vault(provider_key, tenant_id="t1")))
    assert ingest().accepted
    state, = captured
    act = UnifiedTelegramPolicyV3().propose(state)
    assert act.action == "sales_pipeline@v1"
    payload = {"tenant_id": state.tenant_id, **act.payload}
    build_schema_registry().validate(act.action, payload)
    path = str(tmp_path / "followups.jsonl")
    sales = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON, lead_idempotency_path=path))
    _track(flow)
    envelope = SimpleNamespace(decision=SimpleNamespace(decision_id="d1", correlation_id="c1"))
    inbound = partial(handle_sales_pipeline, effects=flow.effects, env=envelope, event_store=flow.store)
    assert inbound(payload)["ok"]
    sales(business_id=B, op="followup_plan", arg="1 | 1 | Напоминаю о записи")
    planned = _state(flow).followup_id
    assert planned and not ingest().accepted and len(captured) == 1
    assert inbound(payload)["ok"]
    assert _state(flow).followup_id == planned
    _provider_send(flow)
    dispatch = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON + 2 * H, lead_idempotency_path=path))
    assert "Подтверждено провайдером: 1" in dispatch(business_id=B, op="followup_dispatch")[1]
    dispatch(business_id=B, op="followup_dispatch")
    send, = [m for m in flow.effects.sent if m["text"] == "Напоминаю о записи"]
    assert send["channel"] == channel
    assert send["track_payload"]["_provider_native"] == {
        "provider_key": provider_key, "business_id": B,
        **({"peer_id": "700001", "provider_account_id": "1"} if channel == "vk" else
           {"chat_id": "171717", "provider_account_id": "100100"}),
    }
    assert not _state(flow).followup_id


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_group_chat_never_becomes_followup_coordinate(provider_key):
    from runtime.business_autonomy.provider_webhook_route_registry import ProviderWebhookRouteRegistry

    body = CASES[provider_key]["body"](SECRET)
    if provider_key == "vk_messaging":
        body["object"]["message"]["peer_id"] = 2000000111
    else:
        body["message"]["recipient"]["chat_type"] = "chat"
    route, = ProviderWebhookRouteRegistry().extract_many(provider_map()[provider_key], {}, json.dumps(body).encode())
    assert route["messaging_ingress"]["chat_id"]
    assert not route["sales_account"]


@pytest.mark.parametrize("provider_key", sorted(CASES))
def test_prepared_followup_uses_only_bound_provider_account_and_recipient(provider_key):
    from urllib.parse import parse_qs, urlsplit

    is_vk = provider_key == "vk_messaging"
    account, address = ("1", {"peer_id": "700001"}) if is_vk else ("100100", {"chat_id": "171717"})
    provider = provider_map()[provider_key]
    client = VendorHttpLiveTransport(_vault(provider_key), provider_key)
    payload = {"user_id": "700001", "text": "Напоминание", **address}
    rejected = client.execute(provider=provider, tenant_id=T, business_id=B,
                              operation="message_send", payload={**payload, "provider_account_id": "900"})
    assert rejected["reason"] == "provider_account_mismatch" and not rejected["network_capable"]
    prepared = client.execute(provider=provider, tenant_id=T, business_id=B,
                              operation="message_send", payload={**payload, "provider_account_id": account})
    assert prepared["_prepared_only"]
    request = prepared["request"]
    if is_vk:
        assert request["form_body"]["peer_id"] == "700001"
    else:
        assert parse_qs(urlsplit(request["url"]).query) == {"chat_id": ["171717"]}


@pytest.mark.parametrize("provider_key", sorted(CASES))
@pytest.mark.parametrize("cancelled", [None, "before_approval", "after_enqueue", "quiet", "quiet_then_optout"])
def test_owner_approval_rechecks_followup_and_records_acceptance(provider_key, cancelled, flow, tmp_path, monkeypatch):
    from functools import partial
    from types import SimpleNamespace

    from application.business_autonomy.provider_runtime_contract import ProviderSyncRunResult
    from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
    from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
    from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
    from runtime.messaging.outbound_message import build_outbound_message
    from runtime.platform.delivery_state import get_receipt
    from runtime.queue.job_store_sqlite import SqliteJobStore
    from tests.unit.telegram_p1a.test_p1_21_followup_confirmed_delivery import NOON, H, _state, _track

    channel = CASES[provider_key]["channel"]
    is_vk = channel == "vk"
    account, address = ("1", {"peer_id": "700001"}) if is_vk else ("100100", {"chat_id": "171717"})
    ctx, requests = {}, []
    monkeypatch.setenv("DELIVERY_STATE_DB_PATH", str(tmp_path / "receipt.db"))
    monkeypatch.setattr("time.time", lambda: (NOON + 2 * H) / 1000)
    _track(flow)
    path = str(tmp_path / "followups.jsonl")
    sales = partial(handle_sales_pipeline, event_store=flow.store, lead_idempotency_path=path)
    envelope = SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c", action="sales_pipeline@v1", payload={"tenant_id": "t1", "op": "followup_dispatch"}))
    assert sales({"tenant_id": "t1", "business_id": B, "user_id": "700001", "op": "inbound",
                  "arg": "Хочу записаться", "channel": channel, "provider_account_id": account,
                  "chat_id": next(iter(address.values()))}, flow.effects, envelope, now_ms=NOON)["ok"]
    flow.run(partial(handle_sales_pipeline, now_ms=NOON), business_id=B, op="followup_plan", arg="1 | 1 | Напоминаю")

    class ApprovalQueue:
        provider_registry = SimpleNamespace(get=lambda key: provider_map()[key])

        def execute_queued_provider_sync(self, **kw):
            ctx.update(kw["approval_completion_context"]["sales_followup"])
            return {"dispatch": {"queued": False, "metadata": {"provider_write_guard": {
                "metadata": {"approval": {"approval_id": "ap-1"}}}}}}

    def send(**kw):
        if kw.get("text") != "Напоминаю":
            return original_send(**kw)
        flow.effects.sent.append(kw)
        msg = build_outbound_message(**{k: kw[k] for k in (
            "decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "text", "track_payload", "channel")},
            reply_markup=None, callback_query_id=None, track_event_type=None, priority="normal", critical=True)
        delivery = _NativeProviderQueueAdapter(channel, service_factory=ApprovalQueue).send(msg)
        assert delivery.mode == "approval_required"
        return {"ok": delivery.ok, "meta": {"delivery_key": msg.delivery_key, "mode": delivery.mode}}

    original_send = flow.effects.send_message
    flow.effects.send_message = send
    dispatch = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOON + 2 * H, lead_idempotency_path=path))
    assert "требуют сверки: 1" in dispatch(business_id=B, op="followup_dispatch")[1]
    pending = _state(flow)
    assert pending.followup_pending_id == ctx["followup_id"] and get_receipt(ctx["delivery_key"]) is None
    if cancelled == "before_approval":
        flow.run(partial(handle_sales_pipeline, now_ms=NOON + H), business_id=B, op="optout", arg="1 | подтвердить")

    executed = []
    def run(**kw):
        executed.append(kw)
        return ProviderSyncRunResult(provider_key, "message_send", "live", "live_executed", True,
                                     {"parsed_response": {"resource_id": "accepted-by-provider"}})

    queue_args = dict(secret_vault=InMemorySecretVault(), live_runtime=SimpleNamespace(run=run),
                      customer_event_store=flow.store)
    sqlite = tmp_path / "jobs.sqlite3"
    class Queue:
        def execute_queued_provider_sync(self, **kw):
            runtime = ProviderQueueExecutionRuntime(
                **queue_args, store=SqliteJobStore(sqlite),
                write_guard=SimpleNamespace(evaluate=lambda **_: SimpleNamespace(
                    allowed=True, metadata={}, to_metadata=lambda: {})))
            requests.append(runtime.enqueue_sync(
                provider=provider_map()[kw["provider_key"]], tenant_id=kw["tenant_id"],
                business_id=kw["business_id"], operation=kw["operation"], mode=kw["mode"],
                payload=kw["payload"], approval_completion_context=kw["approval_completion_context"]))
            return {"result": {"accepted": False, "status": "queued"}}

    approved_payload = {**address, "provider_account_id": account, "message" if is_vk else "text": "Напоминаю"}
    metadata = {"action_name": f"provider.{provider_key}.message_send", "decision_id": "d",
                "approval_resume_context": {"provider_key": provider_key, "business_id": B, "operation": "message_send", "payload": approved_payload},
                "approval_completion_context": {"sales_followup": ctx}}
    approval = SimpleNamespace(status="approved", request=SimpleNamespace(tenant_id="t1", subject_id="d", approval_id="ap-1", metadata=metadata))
    handler = ProviderAdminRouteHandlers(service_factory=lambda **_: Queue(), customer_event_store=flow.store,
        decision_loader=lambda **_: envelope, approval_store_factory=lambda: {"ap-1": approval})
    if cancelled == "before_approval":
        with pytest.raises(RuntimeError, match="sales_followup_no_longer_eligible"):
            handler.resume_approved_message(tenant_id="t1", approval_id="ap-1")
        assert requests == [] and get_receipt(ctx["delivery_key"]) is None
        return

    handler.resume_approved_message(tenant_id="t1", approval_id="ap-1")
    assert len(requests) == 1 and requests[0].queued
    assert get_receipt(ctx["delivery_key"]) is None
    if cancelled == "after_enqueue":
        flow.run(partial(handle_sales_pipeline, now_ms=NOON + H), business_id=B, op="optout", arg="1 | подтвердить")
    worker = ProviderQueueExecutionRuntime(**queue_args, store=SqliteJobStore(sqlite))
    tick = partial(worker.tick, provider_registry=provider_map(), tenant_id="t1", job_id=requests[0].job_id)
    if cancelled in {"quiet", "quiet_then_optout"}:
        from datetime import UTC, datetime

        from runtime.queue.job_contract import JobState

        # Midnight local is quiet in both UTC and the default Moscow zone.
        late = NOON + 15 * H
        monkeypatch.setattr("time.time", lambda: late / 1000)
        clock = datetime.fromtimestamp(late / 1000, UTC)
        monkeypatch.setattr("runtime.queue.job_worker.normalize_now", lambda now=None: now or clock)
        assert tick()["retried"] == 1
        pending_job = worker.store.get(tenant_id="t1", job_id=requests[0].job_id)
        assert pending_job.state is JobState.PENDING
        assert pending_job.run_at > clock
        assert tick()["claimed"] == 0
        assert not executed and get_receipt(ctx["delivery_key"]) is None
        clock = pending_job.run_at
        monkeypatch.setattr("time.time", clock.timestamp)
        if cancelled == "quiet_then_optout":
            flow.run(partial(handle_sales_pipeline, now_ms=late), business_id=B, op="optout", arg="1 | подтвердить")
    tick()
    if cancelled in {"after_enqueue", "quiet_then_optout"}:
        assert not executed and get_receipt(ctx["delivery_key"]) is None
        return
    assert len(executed) == 1 and executed[0]["_approval_completion_context"] == {"sales_followup": ctx}
    receipt = get_receipt(ctx["delivery_key"])
    assert receipt["delivery_phase"] == "accepted_for_delivery" and receipt["external_id"] == "accepted-by-provider"
    dispatch(business_id=B, op="followup_dispatch")
    assert not _state(flow).followup_pending_id
    assert len([m for m in flow.effects.sent if m["text"] == "Напоминаю"]) == 1
