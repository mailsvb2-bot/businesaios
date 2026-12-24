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
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_catalog import provider_map
from application.business_autonomy.provider_messaging_binding import PRIVATE_PROGRAM_RECIPIENTS, private_program_account
from application.commerce.phase18_program_lesson_delivery import validate_program_customer_reply
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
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
    digest = hmac.new(secret.encode(), body, hashlib.sha256)
    if channel == "line":
        return {"X-Line-Signature": base64.b64encode(digest.digest()).decode()}
    if channel == "viber":
        return {"X-Viber-Content-Signature": digest.hexdigest()}
    return {"X-Hub-Signature-256": "sha256=" + digest.hexdigest()}


@pytest.mark.parametrize("channel", sorted(PRIVATE_PROGRAM_RECIPIENTS))
def test_private_program_progress_and_completion_signed_http(channel, tmp_path, monkeypatch):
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
    }[channel]
    secret = "vendor-signature-test"

    def seed(name, value, business="b1"):
        vault.seed_plaintext(ref=SecretRef(tenant_id="t", connector_id=provider.connector_id,
            scope=business, secret_name=f"{provider.connector_id}.{name}"), plaintext=value)

    for business in ("b1", "b2"):
        seed(signing_field, secret, business)
        seed(account_field, configured, business)
        seed("webhook_secret", "bridge-key", business)
        for extra in ("access_token", "channel_access_token", "verify_token", "sender_name"):
            seed(extra, "test-configured", business)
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

        def post(text, *, who="100", business="b1", invalid=False, wrong=False, bridge=False, repeat=None, rotate=False):
            nonlocal seq
            seq += 1
            raw = _request(channel, who, text, repeat or seq, wrong=wrong)
            if rotate and channel == "line":
                raw["destination"] = "ROTATED-BOT"
            elif rotate and channel in {"instagram", "messenger"}:
                raw["entry"][0]["id"] = "901"
                raw["entry"][0]["messaging"][0]["recipient"]["id"] = "901"
            body = json.dumps(raw, sort_keys=True).encode()
            hs = _signature(channel, body, "wrong-secret" if invalid else ("rotated-secret" if rotate and channel == "viber" else secret))
            if bridge:
                hs = {"X-BusinessAIOS-Webhook-Secret": "bridge-key"}
            return client.post(f"/providers/webhook/t/{business}/{provider.provider_key}", content=body, headers=hs)

        assert post("/my_programs", invalid=True).status_code == 403
        assert inbound_actions == []
        first_contact = post("/my_programs")
        assert first_contact.status_code == 200 and "пока не выдали" in fx.sent[-1]["text"]
        customer = customers.find_by_identity(**SCOPE, channel=channel, external_subject="100").customer.customer_id
        assert CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel, external_subject="100",
            provider_account_id=private_program_account(channel, configured)) == customer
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
        programs.record_provider_acceptance(**scope, lesson_position=1, provider_key=provider.provider_key,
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
        account = private_program_account(channel, configured)
        assert card["track_payload"]["_provider_native"]["provider_account_id"] == account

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
        assert payload[PRIVATE_PROGRAM_RECIPIENTS[channel]] == "100"
        assert binding == {"customer_id": customer, "account": account, "recipient": "100"}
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
        assert (wire["recipient"]["id"] if channel in {"instagram", "messenger"} else wire[PRIVATE_PROGRAM_RECIPIENTS[channel]]) == "100"
        assert done in (wire["messages"][0]["text"] if channel == "line" else wire["message"]["text"] if channel in {"instagram", "messenger"} else wire["text"])

        # Replay same exact vendor message, alternate HTTP event headers do not duplicate work.
        before = len(fx.sent)
        assert post(detail, repeat=seq_at_detail).status_code == 200
        assert len(fx.sent) == before
        # Same enrollment token is only a selection, never customer or tenant authority.
        for attack in ({"who": "101"}, {"business": "b2"}):
            assert post(done, **attack).status_code == 200
            assert "недоступна" in fx.sent[-1]["text"]
        assert not programs.list_lesson_completions(**scope)
        changed_account = {"line": "ROTATED-BOT", "viber": "rotated-secret", "instagram": "901", "messenger": "901"}[channel]
        seed(account_field, changed_account)
        assert post(done, rotate=True).status_code == 200
        assert "Не удалось подтвердить" in fx.sent[-1]["text"]
        assert not programs.list_lesson_completions(**scope)
        seed(account_field, configured)
        legacy = customers.ensure_customer_identity(**SCOPE, channel=channel, external_subject="legacy").customer.customer_id
        # A legacy identity was never cryptographically associated with the configured provider account.
        legacy_enrollment = programs.enroll_customer(**SCOPE, actor_id="owner", program_id=program["id"], customer_id=legacy)
        assert post("/my_programs", who="legacy").status_code == 200
        assert "Не удалось подтвердить" in fx.sent[-1]["text"] and legacy_enrollment["id"] not in fx.sent[-1]["text"]
        assert CustomerRegistry.active_identity_owner(store, **SCOPE, channel=channel, external_subject="legacy",
            provider_account_id=private_program_account(channel, configured)) is None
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
