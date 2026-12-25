"""Phase 18: authenticated HTTP publication -> real customer -> approval -> provider proof.

The real durable approval gate is exercised; provider observations are controlled test fixtures. This exercises
real FastAPI auth, owner role, real CRM and Event Spine, not a live provider.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from adapters.api.fastapi.business_workspace_provider_routes import register_business_workspace_provider_routes
from application.business_autonomy.provider_catalog import provider_map
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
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
from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault


@pytest.mark.parametrize(("channel", "provider", "target", "message"), [
    ("telegram", "telegram_bot", "chat_id", "text"),
    ("vk", "vk_messaging", "peer_id", "message"),
    ("max", "max_messaging", "user_id", "text"),
    ("line", "line_messaging", "to", "text"),
    ("viber", "viber_messaging", "receiver", "text"),
    ("instagram", "instagram_messaging", "recipient_id", "text"),
    ("messenger", "messenger_messaging", "recipient_id", "text"),
])
@pytest.mark.parametrize("kind", ["link", "video", "image", "document", "audio", "task", "mixed"])
def test_real_owner_http_program_to_provider_acceptance_is_durable_and_isolated(
    tmp_path, monkeypatch, kind, channel, provider, target, message,
):
    monkeypatch.setenv("BAI_PROGRAM_LESSON_COMPLETION_ENABLED", "1")
    lesson = {"title": "Intro", "content_kind": kind, "content_ref": "https://example.org/material"}
    if kind != "link":
        monkeypatch.setenv("BAI_PROGRAM_LESSON_MATERIALS_ENABLED", "1")
        lesson["materials"] = [
            {"title": "Слайды", "content_kind": "document", "content_ref": "https://example.org/slides.pdf"},
            {"title": "Разбор", "content_kind": "video", "content_ref": "https://example.org/video.mp4"},
        ]
    event_store, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    customers = CustomerRegistry(
        event_store=event_store, idempotency_store=claims,
        pii_vault=InMemorySecretVault(),
    )
    identity = customers.ensure_customer_identity(
        tenant_id="tenant", business_id="business",
        channel=channel, external_subject="123456789",
    )
    programs = ProgramPublicationRegistry(
        event_store=event_store, idempotency_store=claims,
        customer_registry=customers,
    )
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="phase18-delivery-pepper")
    policy = ApiKeyPolicy(store=keys)
    _, owner_key = policy.issue_owner_session(
        tenant_id="tenant", business_id="business", subject="owner",
    )
    _, stranger_key = policy.issue_owner_session(
        tenant_id="tenant", business_id="stranger", subject="stranger",
    )
    _, support_key = keys.issue(
        tenant_id="tenant", subject="support", roles=(RoleId.SUPPORT,),
        scopes=("support_case_manage",), ttl_seconds=3600,
        metadata={"business_id": "business", "principal_kind": "user"},
    )
    approval_store_path = tmp_path / "approvals.json"
    approvals = PersistentApprovalStore(approval_store_path)
    workflow = ApprovalWorkflow(store=approvals)
    guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
        approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
        approval_workflow=workflow), approval_store=approvals)
    decision = None
    history = {}
    class FakeProviderService:
        def find_provider_sync_history_jobs(self, *, tenant_id, business_id, provider_key, queue_job_ids):
            assert (tenant_id, business_id, provider_key) == ("tenant", "business", provider)
            return {key: history[key] for key in queue_job_ids if key in history}

    class FakeProviderAdmin:
        approval_store_factory = staticmethod(lambda: PersistentApprovalStore(approval_store_path))
        decision_loader = staticmethod(lambda **kwargs: SimpleNamespace(decision=decision))
        _service = staticmethod(lambda business_id: FakeProviderService())

    auth = AuthDependencyBundle(
        auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(
            audit_path=tmp_path / "audit.jsonl",
        ).api_surface_guard,
    )
    router = APIRouter()
    register_business_workspace_program_routes(
        router=router, auth_bundle=auth, programs=programs,
        provider_admin_handlers=FakeProviderAdmin(),
    )
    # The actual owner-facing customer endpoint must see the exact same
    # registry and event chronology as program enrollment, not a shadow CRM.
    register_business_workspace_provider_routes(
        router=router, auth_bundle=auth,
        provider_admin_handlers=ProviderAdminRouteHandlers(
            customer_event_store=event_store, customer_registry=customers,
        ),
    )
    app = FastAPI()
    app.include_router(router)
    owner = {"X-API-Key": owner_key}
    stranger = {"X-API-Key": stranger_key}
    support = {"X-API-Key": support_key}
    with TestClient(app, base_url="https://testserver") as client:
        roster = client.get("/business-workspace/customers", headers=owner)
        assert roster.status_code == 200, roster.text
        assert roster.json()["customers"][0]["customer_id"] == identity.customer.customer_id
        assert roster.json()["customers"][0]["identities"][0]["external_subject"] == "123456789"
        assert client.get("/business-workspace/customers", headers=stranger).json()["customers"] == []
        assert client.get("/business-workspace/customers", headers=support).status_code == 403
        pub = client.post("/business-workspace/programs", headers=owner, json={
            "title": "Materials", "idempotency_key": "pub",
            "lessons": [lesson],
        })
        assert pub.status_code == 200, pub.text
        program = pub.json()
        base_path = "/business-workspace/programs/" + program["id"]
        enrolled = client.post(base_path + "/enrollments", headers=owner, json={
            "customer_id": identity.customer.customer_id,
        })
        assert enrolled.status_code == 200, enrolled.text
        enrollment = enrolled.json()
        customer_history = client.get(
            "/business-workspace/customers?customer_id=" + identity.customer.customer_id,
            headers=owner,
        )
        assert customer_history.status_code == 200
        assert any(
            row["kind"] == "program.enrollment_created"
            for row in customer_history.json()["timeline"]["entries"]
        )
        lesson_path = (
            base_path + "/enrollments/" + enrollment["id"] + "/lessons/1"
        )
        send_path = lesson_path + f"/send-plan?channel={channel}"
        for headers, expected in (({}, 401), (support, 403), (stranger, 404)):
            assert client.get(send_path, headers=headers).status_code == expected
        plan_result = client.get(send_path, headers=owner)
        assert plan_result.status_code == 200, plan_result.text
        assert "no-store" in plan_result.headers["cache-control"]
        plan = plan_result.json()
        assert plan["recipient"] == "123456789"
        assert plan["execution_allowed"] is False
        assert plan["next_boundary"] == "/actions/execute"
        assert "https://example.org/material" in plan["text"]
        if kind != "link":
            assert "Слайды: https://example.org/slides.pdf\nРазбор: https://example.org/video.mp4" in plan["text"]
        assert client.get(send_path, headers=owner).json() == plan
        assert client.get(lesson_path + "/send-plan?channel=email", headers=owner).status_code == 409
        assert client.get(lesson_path + "/send-plan?channel=wrong", headers=owner).status_code == 422

        decision_id = f"api-command:tenant:program-{enrollment['id']}-1"
        decision = SimpleNamespace(decision_id=decision_id, action="send_message@v1",
            payload={
                "business_id": "business", "provider_key": provider,
                "user_id": plan["recipient"], "text": plan["text"],
            })
        rec_path = lesson_path + "/reconcile"
        outcomes_path = base_path + "/enrollments/" + enrollment["id"] + "/provider-outcomes"
        initial = client.get(outcomes_path, headers=owner)
        assert initial.status_code == 200 and initial.headers["cache-control"] == "private, no-store"
        assert initial.json()["continuation"] == {"state": "requires_owner_review", "lesson_position": 1}
        before = len(event_store)
        assert client.post(rec_path, headers=owner, json={"channel": channel}).json()["status"] == "approval_lookup_unconfirmed"
        # Obtain the real persisted request shape, not a SimpleNamespace with a
        # non-existent subject_fingerprint property. The guard performs no send.
        from runtime.business_autonomy.provider_payload_normalizers import ProviderPayloadNormalizers
        payload = ProviderPayloadNormalizers().normalize_outbound(provider=provider_map()[provider],
            operation="message_send", payload={target: plan["recipient"], message: plan["text"]})
        payload["_approval"] = {"decision_id": decision_id, "execution_id": "program-exec-1"}
        completion_context = {"program_lesson": {
            "program_id": program["id"], "enrollment_id": enrollment["id"], "lesson_position": 1,
            "channel": channel, "recipient": plan["recipient"],
        }}
        requested = guard.evaluate(provider=provider_map()[provider], operation="message_send", mode="live",
                                   tenant_id="tenant", business_id="business", payload=payload, approval_completion_context=completion_context)
        assert not requested.allowed and requested.reason == "approval_submitted_awaiting_operator"
        approval_id = requested.metadata["approval"]["approval_id"]
        approval = PersistentApprovalStore(approval_store_path).get(approval_id)
        assert approval is not None and not hasattr(approval.request, "subject_fingerprint")
        subject_fingerprint = approval.request.metadata["subject_fingerprint"]
        assert subject_fingerprint == requested.metadata["approval"]["subject_fingerprint"]
        assert approval.request.metadata["approval_request_fingerprint"] != subject_fingerprint
        body = {"channel": channel, "approval_id": approval_id}
        for headers, status in (({}, 401), (support, 403), (stranger, 404)):
            assert client.post(rec_path, headers=headers, json=body).status_code == status
            assert client.post(rec_path, headers=headers, json={"channel": channel}).status_code == status
            assert client.get(outcomes_path, headers=headers).status_code == status
        assert client.post(rec_path, headers=owner, json={**body, "delivered": True}).status_code == 422
        assert client.post(rec_path, headers=owner, json={"channel": channel, "approval_id": "not-owned"}).status_code == 404
        waiting = client.post(rec_path, headers=owner, json={"channel": channel})
        assert waiting.status_code == 200 and waiting.json()["status"] == "awaiting_owner_approval"
        assert len(event_store) == before
        workflow.evaluate(ApprovalDecision(approval_id=approval_id, tenant_id="tenant", actor_id="owner-approver",
            role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="synthetic test"))
        payload["_approval"]["approval_id"] = approval_id
        allowed = guard.evaluate(provider=provider_map()[provider], operation="message_send", mode="live",
                                 tenant_id="tenant", business_id="business", payload=payload, approval_completion_context=completion_context)
        assert allowed.allowed
        assert allowed.metadata["approval"]["subject_fingerprint"] == subject_fingerprint
        pending = client.post(rec_path, headers=owner, json={"channel": channel})
        assert pending.status_code == 200 and pending.json()["status"] == "awaiting_provider_evidence"
        assert len(event_store) == before

        job_id = f"provider-sync-{provider}-" + subject_fingerprint[:32]
        history[job_id] = {
            "tenant_id": "tenant", "business_id": "business",
            "provider_key": provider, "queue_job_id": job_id,
            "operation": "message_send", "mode": "live",
            "status": "live_executed", "accepted": True,
            "parsed_response": {"resource_id": "provider-ack-1"},
            "history_id": "real-provider-evidence-1",
            "recorded_at_utc": "2026-10-10T16:10:00+00:00",
        }
        first = client.post(rec_path, headers=owner, json={"channel": channel})
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "provider_accepted"
        assert first.json()["recipient_delivery_confirmed"] is False
        assert first.json()["outcome"]["customer_id"] == identity.customer.customer_id
        assert len(event_store) == before + 1
        timeline_after = client.get(
            "/business-workspace/customers?customer_id=" + identity.customer.customer_id,
            headers=owner,
        )
        assert timeline_after.status_code == 200
        events = timeline_after.json()["timeline"]["entries"]
        provider_entries = [row for row in events if row["kind"] == "program.lesson_provider_accepted"]
        assert len(provider_entries) == 1
        assert provider_entries[0]["title"] == "Урок принят провайдером; доставка клиенту не подтверждена"
        again = client.post(rec_path, headers=owner, json=body)
        assert again.status_code == 200 and again.json() == first.json()
        assert len(event_store) == before + 1
        evidence = client.get(outcomes_path, headers=owner)
        assert evidence.status_code == 200
        assert evidence.json()["outcomes"] == [first.json()["outcome"]]
        assert evidence.json()["continuation"] == {"state": "awaiting_completion", "lesson_position": 1}
        # A stale program card cannot prepare another send after verified provider acceptance.
        duplicate_plan = client.get(send_path, headers=owner)
        assert duplicate_plan.status_code == 409
        assert duplicate_plan.json()["detail"] == "program_lesson_already_provider_accepted"
        assert len(event_store) == before + 1
        restarted = ProgramPublicationRegistry(
            event_store=event_store, idempotency_store=claims,
            customer_registry=customers,
        )
        assert restarted.list_lesson_provider_outcomes(
            tenant_id="tenant", business_id="business",
            program_id=program["id"], enrollment_id=enrollment["id"],
        ) == evidence.json()["outcomes"]
        assert len(event_store) == before + 1

        # A second program may have identical title, recipient and lesson
        # content. It must NOT reuse the first program's real approval/history.
        before_second_program = len(event_store)
        twin_response = client.post("/business-workspace/programs", headers=owner, json={
            "title": "Materials", "idempotency_key": "pub-identical-twin",
            "lessons": [lesson],
        })
        assert twin_response.status_code == 200, twin_response.text
        twin = twin_response.json()
        twin_enrolled = client.post(
            f'/business-workspace/programs/{twin["id"]}/enrollments',
            headers=owner, json={"customer_id": identity.customer.customer_id},
        )
        assert twin_enrolled.status_code == 200, twin_enrolled.text
        twin_lesson = (
            f'/business-workspace/programs/{twin["id"]}/enrollments/'
            f'{twin_enrolled.json()["id"]}/lessons/1'
        )
        twin_plan = client.get(twin_lesson + f"/send-plan?channel={channel}", headers=owner)
        assert twin_plan.status_code == 200
        assert twin_plan.json()["recipient"] == plan["recipient"]
        assert twin_plan.json()["text"] != plan["text"]
        forged_reconciliation = client.post(
            twin_lesson + "/reconcile", headers=owner, json=body,
        )
        assert forged_reconciliation.status_code == 422, forged_reconciliation.text
        assert forged_reconciliation.json()["detail"] == "program_delivery_approval_content_mismatch"
        assert len(event_store) == before_second_program + 2
        # Explicit rejected record is terminal; multiple matching archived
        # attempts require owner disambiguation, no further fact or send.
        denied_id = "denied-" + approval_id
        workflow.submit(replace(approval.request, approval_id=denied_id))
        workflow.evaluate(ApprovalDecision(approval_id=denied_id, tenant_id="tenant", actor_id="owner-approver",
            role_id=RoleId.OWNER, outcome=ApprovalOutcome.REJECT, rationale="synthetic rejection"))
        denied = client.post(rec_path, headers=owner, json={"channel": channel, "approval_id": denied_id})
        assert denied.status_code == 200 and denied.json()["status"] == "approval_not_granted"
        ambiguous = client.post(rec_path, headers=owner, json={"channel": channel})
        assert ambiguous.status_code == 200 and ambiguous.json()["status"] == "approval_lookup_ambiguous"
        assert len(event_store) == before_second_program + 2
        # Non-approved records must also match the exact enrollment.
        assert client.post(twin_lesson + "/reconcile", headers=owner,
            json={"channel": channel, "approval_id": denied_id}).status_code == 422



def test_lesson_provider_recipient_projection_rejects_ambiguous_or_boolean_aliases():
    """Never attribute a provider action to a different customer identity."""
    import pytest

    from application.commerce.phase18_program_lesson_delivery import _recipient_and_text

    # MAX's chat_id is not the verified learner's user_id, even if the
    # numeric values happen to be equal. Never attest that wrong coordinate.
    for payload in (
        {"user_id": "customer-A", "chat_id": "customer-B", "text": "Lesson"},
        {"user_id": "customer-A", "chat_id": "customer-A", "text": "Lesson"},
        {"user_id": True, "chat_id": "customer-A", "text": "Lesson"},
        {"chat_id": "customer-A", "text": "Lesson"},
    ):
        with pytest.raises(ValueError, match="program_delivery_max_requires_user_id"):
            _recipient_and_text(provider_key="max_messaging", payload=payload)
    assert _recipient_and_text(provider_key="max_messaging",
        payload={"user_id": "customer-A", "text": "Lesson"}) == ("customer-A", "Lesson")
    assert _recipient_and_text(provider_key="max_messaging",
        payload={"user_id": True, "text": "Lesson"}) == ("", "Lesson")
