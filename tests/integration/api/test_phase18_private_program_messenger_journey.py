"""Signed native customer messages -> existing program handler -> scoped proof and guarded reply.

The HTTP ingress, policy, CRM, program registry, handler and provider approval are real.
Only DecisionCore's envelope/transport effect and the downstream provider network are
test stand-ins. A provider-approved payload is not a claim of live delivery.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_catalog import provider_map
from application.business_autonomy.provider_messaging_binding import (
    PRIVATE_EVENT_RECIPIENTS,
    private_program_account,
)
from application.commerce.phase18_program_lesson_delivery import validate_program_customer_reply
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from contracts.messaging_channels import slack_event_account
from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
from crm.customer_registry import CustomerRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from execution.approval_execution_gate import ApprovalExecutionGate
from execution.approval_policy_engine import ApprovalPolicyEngine
from governance.approval_contract import ApprovalDecision, ApprovalOutcome
from governance.approval_store import PersistentApprovalStore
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
from runtime.handler_impl.domains.business_flow_ops import handle_bookings
from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
from runtime.messaging.bridge import _bind_native_provider_context
from runtime.messaging.outbound_message import OutboundMessage
from runtime.queue.job_store_sqlite import SqliteJobStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault
from tests.unit.p5.test_p5_5_business_role_bindings import Effects, _store

SCOPE = {"tenant_id": "t", "business_id": "b1"}


def _request(channel, subject, text, seq, *, wrong=False):
    """Emit real-shaped private native messages (wrong is group/echo or wrong account)."""
    if channel == "slack":
        return {"type": "event_callback", "team_id": "T01", "api_app_id": "A01", "event_id": f"Ev{seq}",
                "event": {"type": "message", "channel_type": "channel" if wrong else "im", "channel": "D01",
                          "user": subject, "text": text, "ts": str(seq)}}
    if channel == "line":
        return {"destination": "LINEBOT", "events": [{
            "type": "message", "webhookEventId": f"evt{seq}",
            "source": {"type": "group" if wrong else "user", "userId": subject, **({"groupId": "group-a"} if wrong else {})},
            "message": {"type": "text", "id": f"m{seq}", "text": text},
        }]}
    if channel == "viber":
        return {"event": "message", "timestamp": 1800000000000, "message_token": seq,
                "sender": {"id": subject}, "message": {"type": "text", "text": text},
                **({"chat_id": "wrong-chat"} if wrong else {})}
    return {"object": "instagram" if channel == "instagram" else "page", "entry": [{"id": "900", "messaging": [{
        "sender": {"id": subject}, "recipient": {"id": "900"},
        "timestamp": 1800000000000, "message": {"mid": f"mid{seq}", "text": text, **({"is_echo": True} if wrong else {})},
    }]}]}


def _signature(channel, body, secret):
    if channel == "slack":
        ts = str(int(time.time()))
        return {"X-Slack-Request-Timestamp": ts,
                "X-Slack-Signature": "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()}
    digest = hmac.new(secret.encode(), body, hashlib.sha256)
    if channel == "line":
        return {"X-Line-Signature": base64.b64encode(digest.digest()).decode()}
    if channel == "viber":
        return {"X-Viber-Content-Signature": digest.hexdigest()}
    return {"X-Hub-Signature-256": "sha256=" + digest.hexdigest()}


@pytest.mark.parametrize("channel", sorted(PRIVATE_EVENT_RECIPIENTS))
@pytest.mark.parametrize("order_cabinet", [False, True])
def test_private_program_progress_and_completion_signed_http(channel, order_cabinet, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_SAFETY_SIGNING_SECRET", "test-private-program-signing")
    monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "1")
    store, claims, vault = _store("b1", "b2"), InMemoryIdempotencyStore(), InMemorySecretVault()
    provider = provider_map()[channel + "_messaging"]
    signing_field, account_field, configured = {
        "line": ("channel_secret", "bot_user_id", "LINEBOT"),
        "viber": ("auth_token", "auth_token", "vendor-signature-test"),
        "instagram": ("app_secret", "ig_user_id", "900"),
        "messenger": ("app_secret", "page_id", "900"),
        "slack": ("webhook_secret", "team_id", "T01"),
    }[channel]
    secret = "vendor-signature-test"

    def seed(name, value, business="b1"):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t", connector_id=provider.connector_id,
            scope=business, secret_name=f"{provider.connector_id}.{name}"), plaintext=value)

    for business in ("b1", "b2"):
        seed(signing_field, secret, business)
        seed(account_field, configured, business)
        seed("webhook_secret", secret if channel == "slack" else "bridge-key", business)
        if channel == "slack":
            seed("api_app_id", "A01", business)
            seed("bot_token", "xoxb-test", business)
        for extra in ("access_token", "channel_access_token", "verify_token", "sender_name"):
            seed(extra, "test-configured", business)
    actor = "U100" if channel == "slack" else "100"
    dm = "D01" if channel == "slack" else actor
    account = slack_event_account(configured, "A01", dm) if channel == "slack" else private_program_account(channel, configured)
    customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
    programs = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
    owner = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="phase18-private-program")
    policy = ApiKeyPolicy(store=owner)
    _, owner_key = policy.issue_owner_session(**SCOPE, subject="owner")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy), security_guard=ApiSecurityOwnerBundle.default(
        audit_path=tmp_path / "security.jsonl").api_surface_guard)
    _, stranger_key = policy.issue_owner_session(tenant_id="t", business_id="b2", subject="foreign")
    fx = Effects()
    inbound_actions = []
    archived = {}
    outcomes = []

    class Core:
        def issue(self, state):
            action = UnifiedTelegramPolicyV3(admin_user_ids=("100",)).propose(state)
            inbound_actions.append(action)
            envelope = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-" + state.transport_message_id,
                correlation_id=state.correlation_id or "test", action=action.action, payload=action.payload))
            archived[envelope.decision.decision_id] = envelope
            return envelope

    class Executor:
        def execute(self, envelope):
            decision = envelope.decision
            assert decision.action == "bookings@v1"
            outcome = handle_bookings({"tenant_id": "t", **decision.payload}, fx, envelope,
                                      event_store=store, organization_idempotency_path=tmp_path / "idempotency.jsonl")
            outcomes.append(outcome)
            return outcome

    ingress = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
        replay_guard=ProviderWebhookReplayGuard(claims), customer_registry=customers,
        inbound_processor=ProviderWebhookInboundProcessor(decision_core=Core(), executor=Executor()))

    class Handler:
        def ingest_provider_webhook(self, *, payload):
            result = ingress.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode(),
                headers=payload["headers"], event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
            # Redact decision objects for the public transport's JSON return.
            return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": ingress.transport_ack_safe(result)}

    router = APIRouter()
    register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
    register_business_workspace_program_routes(router=router, auth_bundle=auth, programs=programs, provider_admin_handlers=object())
    app = FastAPI()
    app.include_router(router)
    headers = {"X-API-Key": owner_key}

    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        seq = 0

        def post(text, *, who="100", business="b1", invalid=False, wrong=False, bridge=False, repeat=None, rotate=False, alternate_dm=False):
            nonlocal seq
            seq += 1
            raw = _request(channel, "U" + who if channel == "slack" else who, text, repeat or seq, wrong=wrong)
            if alternate_dm:
                raw["event"]["channel"] = "D02"
            if rotate and channel == "slack":
                raw["team_id"] = "T02"
            if rotate and channel == "line":
                raw["destination"] = "ROTATED-BOT"
            elif rotate and channel in {"instagram", "messenger"}:
                raw["entry"][0]["id"] = "901"
                raw["entry"][0]["messaging"][0]["recipient"]["id"] = "901"
            body = json.dumps(raw, sort_keys=True).encode()
            hs = _signature(channel, body, "wrong-secret" if invalid else ("rotated-secret" if rotate and channel == "viber" else secret))
            if bridge:
                hs = {"X-BusinessAIOS-Webhook-Secret": secret if channel == "slack" else "bridge-key"}
            return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=body, headers=hs)

        assert post("/my_programs", invalid=True).status_code == 403
        assert inbound_actions == []
        first_contact = post("/my_programs")
        assert first_contact.status_code == 200 and "пока не выдали" in fx.sent[-1]["text"]
        customer = customers.find_by_identity(**SCOPE, channel=channel, external_subject=actor).customer.customer_id
        assert CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel, external_subject=actor,
            provider_account_id=account) == customer
        pub = client.post("/business-workspace/programs", headers=headers, json={"title": "Свой курс", "idempotency_key": "pub",
            "lessons": [{"title": "Учебный материал " + "😀" * 150, "content_kind": "link", "content_ref": "https://example.test/secret"},
                        {"title": "Следующий", "content_kind": "text", "content_ref": "PRIVATE LESSON 2"}]})
        assert pub.status_code == 200, pub.text
        program = pub.json()
        base_path = "/business-workspace/programs/" + program["id"]
        enrolled = client.post(base_path + "/enrollments", headers=headers, json={"customer_id": customer})
        assert enrolled.status_code == 200, enrolled.text
        enrollment = enrolled.json()
        # Real provider-acceptance owner receives synthetic verified outcome.
        scope = dict(**SCOPE, program_id=program["id"], enrollment_id=enrollment["id"])
        if channel == "slack":
            # This pull journey does not enable unsolicited Slack lesson pushes.
            customers.attach_identity(**SCOPE, customer_id=customer, channel="telegram", external_subject="200")
            plan = programs.lesson_send_plan(**scope, lesson_position=1, channel="telegram")
            assert plan["provider_key"] == "telegram_bot" and plan["recipient"] == "200"
        programs.record_provider_acceptance(**scope, lesson_position=1, provider_key="telegram_bot" if channel == "slack" else provider.provider_key,
            approval_id="ap-1", decision_id="lesson-sent", provider_message_id="provider-msg",
            history_id="provider-evidence", recorded_at_ms=1_700_000_000_000)
        outcome_path = base_path + "/enrollments/" + enrollment["id"] + "/provider-outcomes"
        # An authorized native private sender sees own enrollment, with actionable TEXT.
        listed = post("/my_programs")
        assert listed.status_code == 200, listed.text
        view = fx.sent[-1]
        assert view["channel"] == channel and view["business_id"] == "b1"
        assert view["reply_markup"] is None and "Свой курс — 0/2" in view["text"]
        detail = f"bk:program:{enrollment['id']}:0"
        assert detail in view["text"]
        seq_at_detail = seq + 1
        assert post(detail).status_code == 200
        card = fx.sent[-1]
        assert "https://example.test/secret" not in card["text"] and "PRIVATE LESSON" not in card["text"]
        assert len(card["text"].encode("utf-16-le")) // 2 <= 1000
        done = f"bk:done:{enrollment['id']}:1:0"
        assert done in card["text"] and "площадка приняла отправку" in card["text"]
        assert card["track_payload"]["_provider_native"]["provider_account_id"] == account

        expected_wire = done
        if order_cabinet:
            from core.offers.offer_catalog_resolver import OfferCatalogResolver
            from runtime.executor_api_support import build_canonical_program_commerce
            from tests.integration.api.test_phase18_paid_program_commercial_journey import Catalog

            monkeypatch.setattr(OfferCatalogResolver, "resolve", lambda _self, **kw: Catalog().resolve(**kw))
            monkeypatch.setenv("BUSINESAIOS_SECRET_VAULT_BACKEND", "memory")
            _, purchase_service, _, _, _ = build_canonical_program_commerce(
                event_store=store, idempotency_store=claims, canonical_customers=customers)
            paid = programs.publish(**SCOPE, actor_id="owner", title="Свой платный курс", lessons=[
                {"title": "Скрытый урок", "content_kind": "text", "content_ref": "secret material"}],
                access_mode="paid", idempotency_key="paid-own")
            purchase_service.leads.create(**SCOPE, lead_id="lead-buyer", idempotency_key="lead-buyer",
                customer_id=customer, conversation_id="own-dialog", channel=channel)
            for i in range(3):
                order = purchase_service.prepare_purchase(**SCOPE, lead_id="lead-buyer", customer_id=customer,
                    program_id=paid["id"], offer_id="course", idempotency_key=f"own-order-{i}")
                if i == 2:
                    purchase_service.invoices.record_payment(**SCOPE, invoice_id=order.invoice_id,
                        idempotency_key="manual-unverified", amount_minor=order.amount_minor)
            assert post("/my_orders").status_code == 200
            card = fx.sent[-1]
            assert "Свой платный курс" in card["text"] and "1200,00 ₽" in card["text"]
            assert "оплата требует проверки" in card["text"] and "ожидает оплаты" in card["text"]
            assert "оплата подтверждена" not in card["text"] and "secret material" not in card["text"]
            assert "Страница 1/2" in card["text"] and "bk:orders:1" in card["text"]
            assert order.order_id not in card["text"] and order.invoice_id not in card["text"]
            assert post("bk:orders:1").status_code == 200
            assert "Страница 2/2" in fx.sent[-1]["text"]
            for attack in ({"who": "101"}, {"business": "b2"}):
                assert post("/my_orders", **attack).status_code == 200
                assert "Свой платный курс" not in fx.sent[-1]["text"] and "Заказов пока нет" in fx.sent[-1]["text"]
            expected_wire = "Свой платный курс"

        # Exact response goes through the guarded vendor adapter, not raw network.
        approvals = PersistentApprovalStore(tmp_path / "approvals.json")
        workflow = ApprovalWorkflow(store=approvals)
        guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
            approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()), approval_workflow=workflow),
            approval_store=approvals)
        captured = {}
        wire_calls = []

        class Transport:
            def execute(self, **kw):
                wire_calls.append(kw)
                return {"parsed_response": {"ok": True, "resource_id": "provider-fixture-ack"}}

        runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: Transport()}, write_guard=guard, customer_event_store=store)
        queue = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "jobs.db"),
            write_guard=guard, customer_event_store=store)

        class Service:
            provider_registry = provider_map()

            def execute_queued_provider_sync(self, **kw):
                payload = kw["payload"]
                completion = kw["approval_completion_context"]
                captured.update(payload=payload, completion=completion)
                result = queue.enqueue_sync(provider=provider, operation="message_send", mode="live", **SCOPE,
                    payload=payload, approval_completion_context=completion)
                assert not result.queued
                return {"dispatch": vars(result)}

        out = OutboundMessage(**{k: card[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
        queued = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(out))
        assert not queued.ok and queued.mode == "approval_required"
        payload, binding = captured["payload"], captured["completion"]["program_customer_reply"]
        assert payload[PRIVATE_EVENT_RECIPIENTS[channel]] == dm
        assert binding == {"customer_id": customer, "account": account, "recipient": actor}
        validate_program_customer_reply(store, "t", "b1", provider.provider_key, payload, binding)
        workflow.evaluate(ApprovalDecision(approval_id=queued.detail["approval_id"], tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
            outcome=ApprovalOutcome.APPROVE, rationale="test response"))
        payload["_approval"]["approval_id"] = queued.detail["approval_id"]
        assert guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
            payload=payload, approval_completion_context=captured["completion"]).allowed
        assert not guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
            payload=payload, approval_completion_context={}).allowed
        def dispatch(q):
            return q.enqueue_sync(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=payload, approval_completion_context=captured["completion"])
        job = dispatch(queue)
        assert job.queued, job
        queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job.job_id)
        assert len(wire_calls) == 1
        class ResumeService:
            provider_registry = provider_map()

            def execute_queued_provider_sync(self, *, provider_key, worker_id, **kw):
                result = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kw)
                return {"dispatch": vars(result)}

        resume = ProviderAdminRouteHandlers(service_factory=lambda **_: ResumeService(),
            approval_store_factory=lambda: approvals, decision_loader=lambda **kw: archived[kw["decision_id"]], customer_event_store=store)
        assert resume.resolve_approved_message_business_id(tenant_id="t", approval_id=queued.detail["approval_id"]) == "b1"
        resumed = resume.resume_approved_message(tenant_id="t", approval_id=queued.detail["approval_id"])
        assert resumed["business_id"] == "b1" and resumed["decision_id"] == card["decision_id"]
        assert resumed["execution"]["dispatch"]["status"] != "program_customer_reply_blocked"
        # Independently reproduce a delayed job whose customer is archived after enqueue.
        delayed = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "delayed.db"),
            write_guard=guard, customer_event_store=store)
        delayed_job = dispatch(delayed)
        assert delayed_job.queued
        transport = build_live_http_transports(vault, bind_live_network=False)[provider.provider_key]
        assert transport.execute(provider=provider, operation="message_send", **SCOPE, payload={**payload,
            "provider_account_id": "not-current-account"})["reason"] == "provider_account_mismatch"
        prepared = transport.execute(provider=provider, operation="message_send", **SCOPE, payload=payload)
        assert prepared["_prepared_only"] and prepared["request"]["json_body"]
        wire = prepared["request"]["json_body"]
        assert (wire["recipient"]["id"] if channel in {"instagram", "messenger"} else wire[PRIVATE_EVENT_RECIPIENTS[channel]]) == dm
        assert expected_wire in (wire["messages"][0]["text"] if channel == "line" else wire["message"]["text"] if channel in {"instagram", "messenger"} else wire["text"])

        # Replay same exact vendor message, alternate HTTP event headers do not duplicate work.
        before = len(fx.sent)
        assert post(detail, repeat=seq_at_detail).status_code == 200
        assert len(fx.sent) == before
        # Same enrollment token is only a selection, never customer or tenant authority.
        for attack in ({"who": "101"}, {"business": "b2"}):
            assert post(done, **attack).status_code == 200
            assert "недоступна" in fx.sent[-1]["text"]
        if channel == "slack":
            before = len(fx.sent), len(inbound_actions)
            assert post(done, alternate_dm=True).status_code == 403
            assert (len(fx.sent), len(inbound_actions)) == before
            with pytest.raises(RuntimeError, match="program_customer_reply_binding_invalid"):
                validate_program_customer_reply(store, "t", "b1", provider.provider_key, {**payload, "channel": "D02"}, binding)
            assert transport.execute(provider=provider, operation="message_send", **SCOPE, payload={**payload, "channel": "D02"})["reason"] == "provider_account_mismatch"
        assert not programs.list_lesson_completions(**scope)
        changed_account = {"line": "ROTATED-BOT", "viber": "rotated-secret", "instagram": "901", "messenger": "901", "slack": "T02"}[channel]
        seed(account_field, changed_account)
        before = len(fx.sent), len(inbound_actions)
        assert post(done, rotate=True).status_code == 403
        if order_cabinet:
            assert post("/my_orders", rotate=True).status_code == 403
        assert (len(fx.sent), len(inbound_actions)) == before
        assert not programs.list_lesson_completions(**scope)
        seed(account_field, configured)
        legacy = customers.ensure_customer_identity(**SCOPE, channel=channel, external_subject="Ulegacy" if channel == "slack" else "legacy").customer.customer_id
        # A legacy identity was never cryptographically associated with the configured provider account.
        legacy_enrollment = programs.enroll_customer(**SCOPE, actor_id="owner", program_id=program["id"], customer_id=legacy)
        before = len(fx.sent), len(inbound_actions)
        assert post("/my_programs", who="legacy").status_code == 403
        assert (len(fx.sent), len(inbound_actions)) == before
        assert legacy_enrollment["id"] not in fx.sent[-1]["text"]
        assert CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel, external_subject="Ulegacy" if channel == "slack" else "legacy",
            provider_account_id=account) is None
        before = len(fx.sent)
        assert post(done, wrong=True).status_code >= 400
        assert len(fx.sent) == before
        # Native signature must not be substituted by generic shared-secret bridge.
        bridge_response = post(done, bridge=True)
        assert bridge_response.status_code >= 400 and len(fx.sent) == before
        assert not programs.list_lesson_completions(**scope)

        assert post(done).status_code == 200
        assert "Подтверждение учтено" in fx.sent[-1]["text"]
        assert "Пройдено: 1/2" in fx.sent[-1]["text"] and "ожидает подготовки" in fx.sent[-1]["text"]
        assert post(done).status_code == 200
        result = client.get(outcome_path, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["continuation"] == {"state": "requires_owner_review", "lesson_position": 2}
        completion, = result.json()["completions"]
        assert completion["attested_by"] == customer and completion["completion_source"] == "customer_confirmed"
        assert client.get(outcome_path, headers={"X-API-Key": stranger_key}).status_code == 404
        customers.archive_customer(**SCOPE, customer_id=customer)
        delayed.tick(provider_registry=provider_map(), tenant_id="t", job_id=delayed_job.job_id)
        assert len(wire_calls) == 1
        assert dispatch(queue).status == "program_customer_reply_blocked"
        with pytest.raises(RuntimeError, match="program_customer_reply_binding_invalid"):
            resume.resume_approved_message(tenant_id="t", approval_id=queued.detail["approval_id"])
        with pytest.raises(RuntimeError, match="program_customer_reply_binding_invalid"):
            validate_program_customer_reply(store, "t", "b1", provider.provider_key, payload, binding)


@pytest.mark.parametrize("channel", ["instagram", "messenger"])
def test_signed_meta_native_batch_replays_per_message_not_http_request(channel, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    provider, vault = provider_map()[channel + "_messaging"], InMemorySecretVault()
    for name, value in (("app_secret", "app-secret"), ("ig_user_id" if channel == "instagram" else "page_id", "900")):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t", scope="b1", connector_id=provider.connector_id,
            secret_name=f"{provider.connector_id}.{name}"), plaintext=value)
    seen = []

    class Capture:
        def process(self, *, handoff):
            inbound = handoff["inbound_message"]
            seen.append((inbound["transport_message_id"], inbound["user_id"], handoff["verified_provider_account_id"]))
            return {"accepted": True, "decision_envelope": {"decision_id": inbound["transport_message_id"]}}

    service = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
        replay_guard=ProviderWebhookReplayGuard(InMemoryIdempotencyStore()), inbound_processor=Capture())

    a = _request(channel, "101", "/my_programs", 1)
    b = _request(channel, "102", "/my_programs", 2)
    a["entry"][0]["messaging"] += b["entry"][0]["messaging"]

    def ingest():
        body = json.dumps(a).encode()
        return service.ingest(provider=provider, **SCOPE, body=body,
            headers={**_signature(channel, body, "app-secret"), "X-Request-Id": "same-http-request"},
            event_key="same-http-request")

    first = ingest()
    assert first.metadata["batch_event_count"] == 2 and service.transport_ack_safe(first)
    assert seen == [("mid1", "101", "900"), ("mid2", "102", "900")]
    a["entry"][0]["messaging"].reverse()
    repeated = ingest()
    assert repeated.status == "replayed" and service.transport_ack_safe(repeated)
    assert len(seen) == 2


@pytest.mark.parametrize("channel", sorted(PRIVATE_EVENT_RECIPIENTS))
@pytest.mark.parametrize("reschedule", [False, True])
def test_private_event_registration_room_withdrawal_signed_http(channel, reschedule, tmp_path, monkeypatch):
    from application.business_flows import public_events as pe
    from application.business_flows.projection import flow_payloads
    from core.actions.catalog import build_schema_registry
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_event_series
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.integration.api.test_phase18_webinar_participant_journey import (
        create_webinar,
        owner_access,
        owner_commands,
    )

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    claims, vault = SQLiteIdempotencyStore(tmp_path / "claims.db"), InMemorySecretVault()
    provider = provider_map()[channel + "_messaging"]
    signing_field, account_field, configured = {
        "slack": ("webhook_secret", "team_id", "T01"),
        "line": ("channel_secret", "bot_user_id", "LINEBOT"),
        "viber": ("auth_token", "auth_token", "vendor-signature-test"),
        "instagram": ("app_secret", "ig_user_id", "900"),
        "messenger": ("app_secret", "page_id", "900"),
    }[channel]
    secret = "vendor-signature-test"
    actor, target = ("U100", "D01") if channel == "slack" else ("100", "100")

    def seed(name, value, business="b1"):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t", connector_id=provider.connector_id,
            scope=business, secret_name=f"{provider.connector_id}.{name}"), plaintext=value)

    for business in ("b1", "b2"):
        seed(signing_field, secret, business)
        seed(account_field, configured, business)
        seed("webhook_secret", secret if channel == "slack" else "bridge-key", business)
        if channel == "slack":
            seed("api_app_id", "A01", business)
            seed("bot_token", "xoxb-test", business)
        for extra in ("access_token", "channel_access_token", "verify_token", "sender_name"):
            seed(extra, "test-configured", business)
    path = str(tmp_path / "events.db")
    with SqliteEventStore(path) as store:
        route = owner_commands(store, claims, "t", "b1")
        owner_access(store, "t", "b1", True)
        from application.organization.registry import OrganizationRegistry
        OrganizationRegistry(event_store=store, idempotency_store=claims).create(tenant_id="t", business_id="b2", organization_id="b2", name="Foreign", idempotency_key="other-school")
        event = create_webinar(route, store, "t", "b1")
    with SqliteEventStore(path) as store:
        customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        sent, actions, archived = [], [], {}
        fail_projection = True

        class Effects:
            def track_event(self, **kw):
                nonlocal fail_projection
                if fail_projection and kw["payload"].get("step") == "pub_registration_customer":
                    fail_projection = False
                    return {"ok": False}
                store.append_event({"tenant_id": "t", **kw})
                return {"ok": True}

            def send_message(self, **kw):
                sent.append(kw)
                if kw.get("track_event_type"):
                    self.track_event(user_id=kw["user_id"], event_type=kw["track_event_type"], payload=kw["track_payload"],
                                     decision_id=kw["decision_id"], correlation_id=kw["correlation_id"])
                return {"ok": True, "router_evidence": {"source": channel, "message_id": len(sent)}}

        class Core:
            def issue(self, state):
                action = UnifiedTelegramPolicyV3(admin_user_ids=("100",)).propose(state)
                actions.append(action)
                envelope = SimpleNamespace(decision=SimpleNamespace(decision_id="dec-" + state.transport_message_id,
                    correlation_id=state.correlation_id or "test", action=action.action, payload=action.payload))
                archived[envelope.decision.decision_id] = envelope
                return envelope

        class Executor:
            def execute(self, envelope):
                decision = envelope.decision
                assert decision.action == "event_series@v1"
                body = {"tenant_id": "t", **decision.payload}
                build_schema_registry().validate(decision.action, body)
                return handle_event_series(body, Effects(), envelope, event_store=store)

        ingress = ProviderInboundWebhookService(webhook_runtime=ProviderWebhookRuntime(vault),
            replay_guard=ProviderWebhookReplayGuard(claims), customer_registry=customers,
            inbound_processor=ProviderWebhookInboundProcessor(decision_core=Core(), executor=Executor()))

        class Handler:
            def ingest_provider_webhook(self, *, payload):
                result = ingress.ingest(provider=provider, tenant_id=payload["tenant_id"], business_id=payload["business_id"],
                    body=payload["body"] if isinstance(payload["body"], bytes) else payload["body"].encode(),
                    headers=payload["headers"], event_key=payload["event_key"], owner_id=payload["owner_id"], topic=payload["topic"])
                return {"status": result.status, "accepted": result.accepted, "transport_ack_safe": ingress.transport_ack_safe(result)}

        app, router = FastAPI(), APIRouter()
        register_provider_webhook_routes(router=router, provider_admin_handlers=Handler())
        app.include_router(router)
        seq = 0

        def board():
            return pe.replay(flow_payloads(store, tenant_id="t", event_type="event_series@v1"))

        with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
            def post(command, *, who="100", business="b1", wrong=False, bridge=False, rotate=False, repeat=None, alternate_dm=False, stamp="current"):
                nonlocal seq
                seq += 1
                raw = _request(channel, "U" + who if channel == "slack" else who, command, repeat or seq, wrong=wrong)
                if alternate_dm:
                    raw["event"]["channel"] = "D02"
                if rotate and channel == "slack":
                    raw["team_id"] = "T02"
                if rotate and channel == "line":
                    raw["destination"] = "ROTATED-BOT"
                elif rotate and channel in {"instagram", "messenger"}:
                    raw["entry"][0]["id"] = raw["entry"][0]["messaging"][0]["recipient"]["id"] = "901"
                if channel in {"instagram", "messenger"}:
                    import time
                    item = raw["entry"][0]["messaging"][0]
                    if stamp is None:
                        item.pop("timestamp")
                    else:
                        item["timestamp"] = int(time.time()*1000) if stamp == "current" else stamp
                body = json.dumps(raw, sort_keys=True).encode()
                hs = _signature(channel, body, "rotated-secret" if rotate and channel == "viber" else secret)
                if bridge:
                    hs = {"X-BusinessAIOS-Webhook-Secret": secret if channel == "slack" else "bridge-key"}
                return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=body, headers=hs)

            signup = f"/event_register {event.slug} | Anna | anna@example.test"
            assert post(signup, bridge=True, who="bridge").status_code >= 400
            assert post(signup, wrong=True, who="group").status_code >= 400
            assert not board().registrations and not sent
            first = post(signup)
            assert sent and "Привязка клиента не сохранена" in sent[-1]["text"], (first.status_code, first.text, sent, actions)
            reg, = board().registrations.values()
            assert reg.customer_id is None
            assert post(signup).status_code == 200 and "Клиент привязан" in sent[-1]["text"]
            reg, = board().registrations.values()
            account = slack_event_account(configured, "A01", target) if channel == "slack" else private_program_account(channel, configured)
            assert actions[-1].payload["provider_account_id"] == account
            customer = CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel, external_subject=actor, provider_account_id=account)
            assert reg.customer_id == customer
            assert CustomerRegistry.active_identity_owner(store, **SCOPE, channel="email", external_subject="anna@example.test") is None
            assert reg.registered_by == pe.verified_registration_subject(channel, "b1", account, actor)
            assert post(signup).status_code == 200
            assert len(board().registrations) == 1
            room = f"pev:room:{event.slug}"
            for kwargs in ({"who": "101"}, {"business": "b2"}):
                assert post(room, **kwargs).status_code == 200
                assert "https://example.org/room" not in sent[-1]["text"]
            if channel == "slack":
                before = len(sent)
                assert post(room, alternate_dm=True).status_code == 403 and len(sent) == before
            assert post(room).status_code == 200
            msg = sent[-1]
            assert "https://example.org/room" in msg["text"]
            out = OutboundMessage(**{k: msg[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
            native = _bind_native_provider_context(out).track_payload["_provider_native"]
            assert native["channel_id" if channel == "slack" else PRIVATE_EVENT_RECIPIENTS[channel]] == target
            assert native["business_id"] == "b1" and native["provider_account_id"] == account
            captured, wire_calls = {}, []
            approvals = PersistentApprovalStore(tmp_path / "approvals.json")
            workflow = ApprovalWorkflow(store=approvals)
            guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
                approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()), approval_workflow=workflow),
                approval_store=approvals)

            class Wire:
                def execute(self, **kw):
                    wire_calls.append(kw)
                    return {"parsed_response": {"ok": True, "resource_id": "synthetic-room-receipt"}}

            runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: Wire()}, write_guard=guard, customer_event_store=store)
            queue = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "jobs.db"),
                write_guard=guard, customer_event_store=store)

            class Service:
                provider_registry = provider_map()

                def execute_queued_provider_sync(self, *, provider_key, worker_id, **kw):
                    captured.update(provider_key=provider_key, **kw)
                    dispatch = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kw)
                    return {"dispatch": vars(dispatch)}

            result = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(out))
            assert not result.ok and result.mode == "approval_required"
            assert captured["business_id"] == "b1" and captured["provider_key"] == provider.provider_key
            payload = captured["payload"]
            assert payload["provider_account_id"] == account and payload[PRIVATE_EVENT_RECIPIENTS[channel]] == target
            transport = build_live_http_transports(vault, bind_live_network=False)[provider.provider_key]
            prepared = transport.execute(provider=provider, operation="message_send", **SCOPE, payload=payload)
            assert prepared["_prepared_only"] and prepared["request"]["json_body"]
            if channel == "slack":
                assert prepared["request"]["json_body"]["channel"] == target
                assert transport.execute(provider=provider, operation="message_send", **SCOPE,
                    payload={**payload, "channel": "D02"})["reason"] == "provider_account_mismatch"
            completion = captured["approval_completion_context"]
            assert completion == {"event_participant_room": {"account": account, "customer_id": customer,
                "registration_id": reg.registration_id, "recipient": actor,
                "schedule_revision": board().events[event.event_id].schedule_revision}}
            approval_id = result.detail["approval_id"]
            workflow.evaluate(ApprovalDecision(approval_id=approval_id, tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
                outcome=ApprovalOutcome.APPROVE, rationale="synthetic room send"))
            payload["_approval"]["approval_id"] = approval_id
            assert guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=payload, approval_completion_context=completion).allowed
            assert not guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=payload, approval_completion_context={}).allowed

            def dispatch(q):
                return q.enqueue_sync(provider=provider, operation="message_send", mode="live", **SCOPE,
                    payload=payload, approval_completion_context=completion)

            job = dispatch(queue)
            assert job.queued, job
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=job.job_id)
            assert len(wire_calls) == 1
            resume = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(),
                approval_store_factory=lambda: approvals, decision_loader=lambda **kw: archived[kw["decision_id"]], customer_event_store=store)
            assert resume.resume_approved_message(tenant_id="t", approval_id=approval_id)["business_id"] == "b1"
            delayed = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "delayed.db"),
                write_guard=guard, customer_event_store=store)
            delayed_job = dispatch(delayed)
            assert delayed_job.queued
            if reschedule:
                owner_route = owner_commands(store, claims, "t", "b1")
                old_revision = board().events[event.event_id].schedule_revision
                assert "сохранено" in owner_route(
                    f"/event_session_set {event.slug} | {old_revision} | 1 | 2090-02-02 20:17 | 75 | https://example.org/rescheduled")
                current = board().events[event.event_id]
                assert current.schedule_revision == old_revision + 1 and current.local_start_label() == "02.02.2090 20:17"
                assert board().registrations[reg.registration_id] == reg
                assert "изменилось" in owner_route(
                    f"/event_session_set {event.slug} | {old_revision} | 1 | 2090-02-03 20:17 | 75 | https://example.org/stale")
                assert current == board().events[event.event_id]
                with pytest.raises(RuntimeError, match="event_participant_room_no_longer_eligible"):
                    resume.resume_approved_message(tenant_id="t", approval_id=approval_id)
                delayed.tick(provider_registry=provider_map(), tenant_id="t", job_id=delayed_job.job_id)
                assert len(wire_calls) == 1
                assert post(room).status_code == 200 and "02.02.2090 20:17" in sent[-1]["text"]
                assert "https://example.org/rescheduled" in sent[-1]["text"] and "https://example.org/room" not in sent[-1]["text"]
                new_msg = sent[-1]
                new_out = OutboundMessage(**{k: new_msg[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
                new_approval = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(new_out))
                assert new_approval.mode == "approval_required"
                workflow.evaluate(ApprovalDecision(approval_id=new_approval.detail["approval_id"], tenant_id="t", actor_id="owner",
                    role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="synthetic updated room"))
                resumed = resume.resume_approved_message(tenant_id="t", approval_id=new_approval.detail["approval_id"])
                queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=resumed["execution"]["dispatch"]["job_id"])
                assert len(wire_calls) == 2 and "https://example.org/rescheduled" in str(wire_calls[-1]["payload"])
                return
            # A signed private participant can pull the current offer and separately opt in.
            import re
            import time

            from application.business_flows import brand_discovery, event_consent
            owner_sent = []
            owner_route = owner_commands(store, claims, "t", "b1", capture=owner_sent, archive=archived)
            store.append_event({"tenant_id": "t", "event_type": "event_series@v1", "user_id": "owner-a",
                "payload": {"tenant_id": "t", **brand_discovery.save_brand(brand_discovery.Brand("b1", display_name="Школа"))}})
            owner_route(f"/event_offer_set {event.slug} | https://example.org/offer")
            offered = board().events[event.event_id]
            command = f"pev:offer:{event.slug}:{offered.offer_stamp}"
            assert post(f"/event_offers {event.slug}").status_code == 200
            assert command in sent[-1]["text"] and "https://example.org/offer" not in sent[-1]["text"]
            assert post(command, who="101").status_code == 200 and "https://example.org/offer" not in sent[-1]["text"]
            assert post(command, business="b2").status_code == 200 and "https://example.org/offer" not in sent[-1]["text"]
            assert post(command).status_code == 200 and "https://example.org/offer" in sent[-1]["text"]
            offer_msg = sent[-1]
            offer_out = OutboundMessage(**{k: offer_msg[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
            offer_result = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(offer_out))
            assert offer_result.mode == "approval_required"
            offer_payload, offer_context = captured["payload"], captured["approval_completion_context"]
            offer_id = offer_result.detail["approval_id"]
            workflow.evaluate(ApprovalDecision(approval_id=offer_id, tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
                outcome=ApprovalOutcome.APPROVE, rationale="synthetic requested offer"))
            offer_payload["_approval"]["approval_id"] = offer_id
            assert offer_context["event_participant_room"]["offer_stamp"] == offered.offer_stamp
            assert resume.resume_approved_message(tenant_id="t", approval_id=offer_id)["business_id"] == "b1"
            offer_job = delayed.enqueue_sync(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=offer_payload, approval_completion_context=offer_context)
            assert offer_job.queued
            owner_route(f"/event_offer_set {event.slug} | https://example.org/offer-new")
            assert post(command).status_code == 200 and "https://example.org/offer" not in sent[-1]["text"]
            with pytest.raises(RuntimeError, match="event_participant_room_no_longer_eligible"):
                resume.resume_approved_message(tenant_id="t", approval_id=offer_id)
            delayed.tick(provider_registry=provider_map(), tenant_id="t", job_id=offer_job.job_id)
            assert len(wire_calls) == 1
            def history():
                return flow_payloads(store, tenant_id="t", event_type="event_series@v1")
            assert not event_consent.active_channels(history(), reg.registration_id)
            assert post(f"/event_offers {event.slug}").status_code == 200
            allow = re.search(r"pev:allow:[^\s]+", sent[-1]["text"]).group()
            if channel in {"instagram", "messenger"}:
                for bad_stamp in (None, 1, int(time.time()*1000)+86_400_000):
                    assert post(allow, stamp=bad_stamp).status_code == 200
                    assert not event_consent.active_channels(history(), reg.registration_id)
                assert post(allow, bridge=True).status_code >= 400
            assert post(allow, who="101").status_code == 200
            assert not event_consent.active_channels(history(), reg.registration_id)
            assert post(allow).status_code == 200 and "Согласие сохранено" in sent[-1]["text"]
            assert event_consent.active_channels(history(), reg.registration_id) == (channel,)
            assert post(allow).status_code == 200
            initial_grant, = [p for p in history() if p.get("step") == "event_commercial_consent_granted"]
            store.append_event({"tenant_id": "t", "event_type": "event_series@v1", "user_id": "owner-a",
                "payload": {"tenant_id": "t", **brand_discovery.save_brand(brand_discovery.Brand("b1", display_name="Новый бренд"))}})
            assert "Нет подтверждённых" in owner_route(f"/event_message {event.slug} | 1 | Новое предложение")
            assert post(f"/event_offers {event.slug}").status_code == 200 and "Новый бренд" in sent[-1]["text"]
            renewed = re.search(r"pev:allow:[^\s]+", sent[-1]["text"]).group()
            assert renewed != allow
            assert post(allow).status_code == 200 and "Согласие сохранено" not in sent[-1]["text"]
            assert post(renewed).status_code == 200 and "Согласие сохранено" in sent[-1]["text"]
            _, granted = [p for p in history() if p.get("step") == "event_commercial_consent_granted"]
            assert initial_grant["consent_text_sha256"] != granted["consent_text_sha256"]
            if channel in {"instagram", "messenger"}:
                assert type(granted["native_binding"]["interaction_at_ms"]) is int
                assert 0 <= int(time.time()*1000) - granted["native_binding"]["interaction_at_ms"] < 86_400_000
            preview = owner_route(f"/event_message {event.slug} | 1 | Новое предложение")
            assert "получателей 1" in preview, preview
            campaign_key = re.search(r"/event_send [^ ]+ \| ([a-f0-9]+)", preview).group(1)
            owner_route(f"/event_send {event.slug} | {campaign_key}")
            campaign_msg, = [m for m in owner_sent if m.get("transport_guard")]
            campaign_out = OutboundMessage(**{k: campaign_msg[k] for k in ("decision_id", "correlation_id", "tenant_id", "business_id", "user_id", "channel", "text", "track_payload")})
            assert not campaign_msg["transport_guard"](campaign_out) and campaign_msg["reply_markup"] is None
            campaign_result = _NativeProviderQueueAdapter(channel, service_factory=Service).send(_bind_native_provider_context(campaign_out))
            assert campaign_result.mode == "approval_required", campaign_result
            campaign_payload, campaign_context = dict(captured["payload"]), dict(captured["approval_completion_context"])
            campaign_id = campaign_result.detail["approval_id"]
            workflow.evaluate(ApprovalDecision(approval_id=campaign_id, tenant_id="t", actor_id="owner", role_id=RoleId.OWNER,
                outcome=ApprovalOutcome.APPROVE, rationale="synthetic commercial consent"))
            campaign_payload["_approval"]["approval_id"] = campaign_id
            assert campaign_payload["provider_account_id"] == account
            assert campaign_payload[PRIVATE_EVENT_RECIPIENTS[channel]] == target
            if channel in {"instagram", "messenger"}:
                expiry = (granted["native_binding"]["interaction_at_ms"] + 86_400_000) / 1000
                with monkeypatch.context() as clock:
                    clock.setattr(event_consent.time, "time", lambda: expiry)
                    with pytest.raises(RuntimeError, match="event_campaign_no_longer_eligible"):
                        event_consent.validate_approved_campaign(store, "t", "b1", provider.provider_key,
                            campaign_payload, campaign_context["event_campaign"])
            with pytest.raises(ValueError, match="unsupported marketing channel"):
                from datetime import UTC, datetime
                event_consent.grant(board(), registration_id=reg.registration_id, channels=[channel],
                    label="Школа", now=datetime.now(UTC))
            assert guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=campaign_payload, approval_completion_context=campaign_context).allowed
            assert not guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload={**campaign_payload, "provider_account_id": "unbound"}, approval_completion_context=campaign_context).allowed
            assert not guard.evaluate(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=campaign_payload, approval_completion_context={}).allowed
            campaign_job = delayed.enqueue_sync(provider=provider, operation="message_send", mode="live", **SCOPE,
                payload=campaign_payload, approval_completion_context=campaign_context)
            assert campaign_job.queued, campaign_job
            approved_campaign = resume.resume_approved_message(tenant_id="t", approval_id=campaign_id)
            queue.tick(provider_registry=provider_map(), tenant_id="t", job_id=approved_campaign["execution"]["dispatch"]["job_id"])
            assert len(wire_calls) == 2 and "Новое предложение" in str(wire_calls[-1]["payload"])
            assert post(f"/event_revoke {event.slug}").status_code == 200
            assert not event_consent.active_channels(history(), reg.registration_id)
            with pytest.raises(RuntimeError, match="event_campaign_no_longer_eligible"):
                resume.resume_approved_message(tenant_id="t", approval_id=campaign_id)
            delayed.tick(provider_registry=provider_map(), tenant_id="t", job_id=campaign_job.job_id)
            assert len(wire_calls) == 2
            # Synthetic prior consent via canonical fact; the new private control can withdraw it.
            from datetime import UTC, datetime
            grant = event_consent.grant(board(), registration_id=reg.registration_id, channels=["telegram", "email"],
                label="Школа", now=datetime.now(UTC))
            store.append_event({"tenant_id": "t", "event_type": "event_series@v1", "user_id": "100", "payload": {**grant, "business_id": "b1"}})
            assert post(f"/event_revoke {event.slug}", who="101").status_code == 200
            assert event_consent.active_channels(history(), reg.registration_id) == ("email", "telegram")
            assert post(f"/event_revoke {event.slug}").status_code == 200
            assert "Согласие отозвано" in sent[-1]["text"]
            assert not event_consent.active_channels(history(), reg.registration_id)
            assert any(f.get("step") == "event_dispatch_cancelled" and f.get("scope") == "commercial"
                for batch in history() if batch.get("step") == "batch" for f in batch["facts"])
            assert board().registrations[reg.registration_id].status == "registered"
            assert post(f"/event_links {event.slug}").status_code == 200
            assert "пока недоступны" in sent[-1]["text"]
            seed(account_field, {"slack": "T02", "line": "ROTATED-BOT", "viber": "rotated-secret", "instagram": "901", "messenger": "901"}[channel])
            rotated = post(room, rotate=True)
            assert rotated.status_code in {200, 403} and "https://example.org/room" not in sent[-1]["text"]
            assert transport.execute(provider=provider, operation="message_send", **SCOPE, payload=payload)["reason"] == "provider_account_mismatch"
            seed(account_field, configured)
            assert post(f"pev:leave:{event.slug}").status_code == 200
            assert f"pev:leave_yes:{event.slug}" in sent[-1]["text"] and sent[-1]["reply_markup"] is None
            assert post(f"pev:leave_yes:{event.slug}", who="101").status_code == 200
            assert board().registrations[reg.registration_id].status == "registered"
            if channel in {"line", "slack"}:
                assert post(f"pev:leave_yes:{event.slug}").status_code == 200
                assert board().registrations[reg.registration_id].status == "cancelled"
            elif channel == "viber":
                customers.archive_customer(**SCOPE, customer_id=customer)
            else:
                owner_route = owner_commands(store, claims, "t", "b1")
                if channel == "instagram":
                    owner_route(f"/event_room_set {event.slug} | https://example.org/new-room")
                else:
                    owner_route(f"pev:cancel_yes:{event.slug}")
            assert dispatch(queue).status == "event_participant_room_blocked"
            with pytest.raises(RuntimeError, match="event_participant_room_no_longer_eligible"):
                resume.resume_approved_message(tenant_id="t", approval_id=approval_id)
            delayed.tick(provider_registry=provider_map(), tenant_id="t", job_id=delayed_job.job_id)
            assert len(wire_calls) == 2
            if channel != "viber":  # archived identity may fail ingress before the handler
                assert post(room).status_code == 200 and "https://example.org/room" not in sent[-1]["text"]
                if channel == "instagram":
                    assert "https://example.org/new-room" in sent[-1]["text"]
