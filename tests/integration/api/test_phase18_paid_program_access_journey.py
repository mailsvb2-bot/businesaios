"""Real canonical Customer/Program facts; no manual path around paid access."""
from __future__ import annotations

import pytest

from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault


class AuthoritativeGrant:
    def __init__(self):
        self.enabled = False
        self.calls = []

    def require_access(self, **scope):
        self.calls.append(scope)
        return self.enabled


def _environment(channel="telegram"):
    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    customers = CustomerRegistry(
        event_store=events, idempotency_store=claims, pii_vault=InMemorySecretVault(),
    )
    scope = {"tenant_id": "tenant-a", "business_id": "business-a"}
    customer = customers.ensure_customer_identity(
        **scope, channel=channel, external_subject="1234",
    ).customer
    grant = AuthoritativeGrant()
    paid = ProgramPublicationRegistry(
        event_store=events, idempotency_store=claims,
        customer_registry=customers, paid_access_authority=grant,
    )
    published = paid.publish(
        **scope, actor_id="owner", title="Paid course",
        lessons=[{"title": "A", "content_kind": "link",
                  "content_ref": "https://example.org/lesson"}],
        idempotency_key="paid", access_mode="paid",
    )
    return locals()


def test_paid_program_fails_closed_without_backend_authority_and_without_verified_grant():
    ctx = _environment()
    scope, program, cid = ctx["scope"], ctx["published"], ctx["customer"].customer_id
    missing = ProgramPublicationRegistry(
        event_store=ctx["events"], idempotency_store=ctx["claims"],
        customer_registry=ctx["customers"],
    )
    with pytest.raises(RuntimeError, match="program_paid_access_authority_unavailable"):
        missing.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=cid)
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["paid"].enroll_customer(**scope, actor_id="owner",
                                    program_id=program["id"], customer_id=cid)
    assert ctx["paid"].list_enrollments(**scope, program_id=program["id"]) == []
    assert len([e for e in ctx["events"]
                if (e.get("payload") or {}).get("fact_type") == "program.enrollment_created"]) == 0


def test_granted_enrollment_cannot_bypass_revoked_right_at_send_or_provider_outcome():
    ctx = _environment()
    scope, program, cid = ctx["scope"], ctx["published"], ctx["customer"].customer_id
    ctx["grant"].enabled = True
    enrollment = ctx["paid"].enroll_customer(**scope, actor_id="owner",
                                               program_id=program["id"], customer_id=cid)
    assert enrollment["status"] == "awaiting_delivery"
    draft = ctx["paid"].lesson_send_plan(
        **scope, program_id=program["id"], enrollment_id=enrollment["id"],
        lesson_position=1, channel="telegram",
    )
    assert draft["execution_allowed"] is False
    ctx["grant"].enabled = False
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["paid"].enroll_customer(**scope, actor_id="owner",
                                    program_id=program["id"], customer_id=cid)
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["paid"].lesson_send_plan(
            **scope, program_id=program["id"], enrollment_id=enrollment["id"],
            lesson_position=1, channel="telegram",
        )
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["paid"].record_provider_acceptance(
            **scope, program_id=program["id"], enrollment_id=enrollment["id"],
            lesson_position=1, provider_key="telegram_bot",
            approval_id="approval-1", decision_id="decision-1",
            provider_message_id="message-1", history_id="history-1",
            recorded_at_ms=42,
        )


def test_program_access_mode_is_immutable_per_idempotency_identity():
    ctx = _environment()
    scope = ctx["scope"]
    with pytest.raises(RuntimeError, match="program_idempotency_conflict"):
        ctx["paid"].publish(
            **scope, actor_id="owner", title="Paid course",
            lessons=[{"title": "A", "content_kind": "link",
                      "content_ref": "https://example.org/lesson"}],
            idempotency_key="paid", access_mode="free",
        )
    assert ctx["paid"].get(**scope, program_id=ctx["published"]["id"])["access_mode"] == "paid"


def test_free_program_remains_enrollable_without_psp():
    ctx = _environment()
    scope = ctx["scope"]
    free = ProgramPublicationRegistry(
        event_store=ctx["events"], idempotency_store=ctx["claims"],
        customer_registry=ctx["customers"],
    )
    published = free.publish(
        **scope, actor_id="owner", title="Free course",
        lessons=[{"title": "Free", "content_kind": "text",
                  "content_ref": "Welcome"}],
        idempotency_key="free",
    )
    assert published["access_mode"] == "free"
    receipt = free.enroll_customer(
        **scope, actor_id="owner", program_id=published["id"],
        customer_id=ctx["customer"].customer_id,
    )
    assert receipt["status"] == "awaiting_delivery"


def test_customer_progress_never_grants_paid_material_or_commercial_completion():
    ctx = _environment()
    scope, registry, program = ctx["scope"], ctx["paid"], ctx["published"]
    ctx["grant"].enabled = True  # synthetic authority, no bank transaction
    customer = ctx["customer"].customer_id
    enrollment = registry.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=customer)
    enrollment_scope = dict(**scope, program_id=program["id"], enrollment_id=enrollment["id"])
    registry.record_provider_acceptance(**enrollment_scope, lesson_position=1, provider_key="telegram_bot",
                                        approval_id="approval", decision_id="delivery", provider_message_id="mid",
                                        history_id="history", recorded_at_ms=42)
    # Even a previously entitled customer who received a lesson cannot fulfill
    # the commercial order by pressing their own completion button.
    identity = dict(**scope, channel="telegram", external_subject="1234")
    for enabled in (True, False):
        ctx["grant"].enabled = enabled
        view = registry.customer_program_progress(**identity, enrollment_id=enrollment["id"])
        assert view["item"]["free"] is False and view["item"]["completed"] == 0
        assert view["lessons"] == [] and "https://example.org/lesson" not in str(view)
        with pytest.raises(RuntimeError, match="requires_free_enrollment"):
            registry.complete_customer_lesson(**identity, enrollment_id=enrollment["id"], lesson_position=1,
                                               decision_id="customer", recorded_at_ms=43)
    assert registry.list_lesson_completions(**enrollment_scope) == []
    assert registry.commercial_completion_evidence(**enrollment_scope) is None
    ctx["customers"].archive_customer(**scope, customer_id=customer)
    assert registry.customer_program_progress(**identity)["items"] == []
    with pytest.raises(KeyError, match="unavailable"):
        registry.customer_program_progress(**identity, enrollment_id=enrollment["id"])


def test_lesson_binding_rechecks_canonical_entitlement_recipient_and_exact_decision():
    from application.commerce.phase18_program_lesson_delivery import (
        program_lesson_decision_id,
        validate_program_lesson_binding,
    )

    ctx = _environment()
    scope, programs, program = ctx["scope"], ctx["paid"], ctx["published"]
    ctx["grant"].enabled = True
    enrollment = programs.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=ctx["customer"].customer_id)
    binding = dict(program_id=program["id"], enrollment_id=enrollment["id"], lesson_position=1, channel="telegram")
    plan = programs.lesson_send_plan(**scope, **binding)
    binding["recipient"] = plan["recipient"]
    decision_id = program_lesson_decision_id(scope["tenant_id"], enrollment["id"], 1)
    payload = {"chat_id": plan["recipient"], "text": plan["text"]}
    def verify(**changes):
        return validate_program_lesson_binding(**{
            "programs": programs, **scope, "provider_key": "telegram_bot",
            "payload": payload, "binding": binding, "decision_id": decision_id,
            **changes,
        })
    assert verify() == plan
    for changes in ({"programs": None}, {"business_id": "wrong"}, {"decision_id": "wrong"},
                    {"provider_key": "vk_messaging"}, {"payload": {**payload, "chat_id": "9999"}},
                    {"binding": {**binding, "lesson_position": 2}}):
        with pytest.raises(RuntimeError):
            verify(**changes)
    ctx["grant"].enabled = False
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        verify()


@pytest.mark.parametrize("stage", ["before_queue", "queued", "after_probe", "valid"])
@pytest.mark.parametrize("channel,provider_key,target", [("telegram","telegram_bot","chat_id"),("vk","vk_messaging","peer_id"),("max","max_messaging","user_id"),("line","line_messaging","to"),("viber","viber_messaging","receiver"),("instagram","instagram_messaging","recipient_id"),("messenger","messenger_messaging","recipient_id")])
def test_paid_lesson_revocation_blocks_real_queue_and_final_provider_write(tmp_path, monkeypatch, stage, channel, provider_key, target):
    from application.business_autonomy.provider_catalog import provider_map
    from execution.approval_execution_gate import ApprovalExecutionGate
    from execution.approval_policy_engine import ApprovalPolicyEngine
    from governance.approval_contract import ApprovalDecision, ApprovalOutcome
    from governance.approval_store import PersistentApprovalStore
    from governance.approval_workflow import ApprovalWorkflow
    from governance.change_control_policy import ChangeControlPolicy
    from governance.rbac_contract import RoleId
    from runtime.business_autonomy.provider_live_sync_runtime import ProviderLiveSyncRuntime
    from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
    from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
    from runtime.queue.job_store_sqlite import SqliteJobStore
    from security.secret_vault import SecretRef

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    ctx = _environment(channel)
    scope, programs, program = ctx["scope"], ctx["paid"], ctx["published"]
    ctx["grant"].enabled = True
    enrollment = programs.enroll_customer(**scope, actor_id="owner", program_id=program["id"], customer_id=ctx["customer"].customer_id)
    binding = dict(program_id=program["id"], enrollment_id=enrollment["id"], lesson_position=1, channel=channel)
    plan = programs.lesson_send_plan(**scope, **binding)
    completion = {"program_lesson": {**binding, "recipient": plan["recipient"]}}
    approvals = PersistentApprovalStore(tmp_path / "approvals.json")
    workflow = ApprovalWorkflow(store=approvals)
    guard = ProviderRuntimeWriteGuard(approval_gate=ApprovalExecutionGate(
        approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
        approval_workflow=workflow), approval_store=approvals)
    provider, vault = provider_map()[provider_key], InMemorySecretVault()
    for name in ("bot_token", "access_token", "bot_id", "group_id", "webhook_secret", "channel_access_token", "auth_token", "channel_secret", "app_secret", "verify_token", "ig_user_id", "page_id", "sender_name"):
        vault.seed_plaintext(ref=SecretRef(tenant_id=scope["tenant_id"], connector_id=provider.connector_id,
            scope=scope["business_id"], secret_name=f"{provider.connector_id}.{name}"), plaintext="123:synthetic")
    calls = []

    class Transport:
        def execute(self, **kwargs):
            calls.append(kwargs)
            return {"ok": True, "result": {"message_id": 123}, "parsed_response": {"ok": True, "resource_id": "123"}}

    runtime = ProviderLiveSyncRuntime(vault, transports={provider.provider_key: Transport()}, write_guard=guard, programs=programs)
    queue = ProviderQueueExecutionRuntime(vault, runtime, store=SqliteJobStore(tmp_path / "jobs.db"), write_guard=guard)
    decision_id = f'api-command:{scope["tenant_id"]}:program-{enrollment["id"]}-1'
    payload = {target: plan["recipient"], "text": plan["text"],
               "_approval": {"decision_id": decision_id, "execution_id": "program-1"}}
    def dispatch(context):
        return queue.enqueue_sync(provider=provider, operation="message_send", mode="live", **scope,
                                  payload=payload, approval_completion_context=context)
    assert not dispatch(None).queued  # legacy generic lesson cannot bypass.
    # Run the actual handler and channel bridge/queue adapter for the first
    # approval, not a handcrafted payload shape that could mask MAX addressing.
    from types import SimpleNamespace

    from runtime.handlers_messaging import _build_send_kwargs
    from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
    from runtime.messaging.bridge import MultiChannelEffectsBridge
    from runtime.messaging.outbound_message import OutboundMessage

    captured = {}
    class Service:
        provider_registry = provider_map()
        def execute_queued_provider_sync(self, *, provider_key, worker_id, **kwargs):
            captured.update(kwargs)
            result = queue.enqueue_sync(provider=self.provider_registry[provider_key], **kwargs)
            return {"dispatch": vars(result)}

    bridge = MultiChannelEffectsBridge()
    adapter = _NativeProviderQueueAdapter(channel, service_factory=Service)
    body = {**scope, "provider_key": provider_key, "channel": channel, "user_id": plan["recipient"],
            "text": plan["text"], "track_payload": {"_program_lesson": binding},
            **({} if channel == "max" else {target: plan["recipient"]})}
    kwargs = _build_send_kwargs(body, SimpleNamespace(decision=SimpleNamespace(decision_id=decision_id, correlation_id="program-test")))
    kwargs.pop("subject")
    kwargs.pop("channel_policy")
    msg = OutboundMessage(**kwargs)
    if channel == "telegram":
        bridge._business_provider_adapters[channel] = adapter
        result = bridge.send_business_provider(msg)
    else:
        bridge._dispatcher.register_adapter(channel, adapter)
        result = bridge.send(msg)
    assert not result.ok and result.mode == "approval_required", result
    assert captured["approval_completion_context"] == completion
    payload = captured["payload"]
    assert str(payload[target]) == plan["recipient"]
    if channel == "max":
        assert not payload.get("chat_id")
    approval = result.detail["approval_id"]
    workflow.evaluate(ApprovalDecision(approval_id=approval, tenant_id=scope["tenant_id"], actor_id="owner-approver",
        role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="synthetic test"))
    payload["_approval"]["approval_id"] = approval
    if stage == "before_queue":
        ctx["grant"].enabled = False
        assert dispatch(completion).status == "program_lesson_blocked"
        assert not calls
        return
    job = dispatch(completion)
    assert job.queued
    if stage == "queued":
        ctx["grant"].enabled = False
    if stage == "after_probe":
        from runtime.business_autonomy.provider_connector_health import ProviderConnectorHealthService
        original = ProviderConnectorHealthService.probe
        def probe(*args, **kwargs):
            ctx["grant"].enabled = False
            return original(*args, **kwargs)
        monkeypatch.setattr(ProviderConnectorHealthService, "probe", probe)
    queue.tick(provider_registry=provider_map(), tenant_id=scope["tenant_id"], job_id=job.job_id)
    assert len(calls) == (1 if stage == "valid" else 0)
