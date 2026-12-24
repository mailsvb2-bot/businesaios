from __future__ import annotations

import pytest

from application.decisioning.authenticated_command import AuthenticatedDecisionCommandBinding
from core.security.keyring import Keyring
from entrypoints.api.request_context import RequestContext
from kernel.decisioning.route_contract import EXPECTED_ISSUER_ID, DecisionRouteViolation


def _binding() -> AuthenticatedDecisionCommandBinding:
    return AuthenticatedDecisionCommandBinding(
        keyring=Keyring({"k1": {"secret": b"test-secret", "revoked": False}}, "k1"),
        clock_ms=lambda: 1_700_000_000_000,
        ttl_ms=60_000,
    )


def _context() -> RequestContext:
    return RequestContext(
        request_id="request-1",
        correlation_id="correlation-1",
        tenant_id="tenant-a",
        actor_id="actor-a",
        subject="subject-a",
        metadata={"authenticated_principal": True},
    )


def test_authenticated_command_binding_emits_verified_envelope_without_selection() -> None:
    envelope = _binding().signed_envelope(
        action="pricing.publish_offer",
        payload={"offer_id": "offer-1", "amount": 199},
        request_context=_context(),
        action_id="action-1",
    )

    envelope.verify()
    decision = envelope.decision
    assert decision.issuer_id == EXPECTED_ISSUER_ID
    assert decision.decision_id == "api-command:tenant-a:action-1"
    assert decision.correlation_id == "correlation-1"
    assert decision.action == "pricing.publish_offer"
    assert decision.payload["tenant_id"] == "tenant-a"
    assert decision.payload["actor_id"] == "actor-a"
    assert decision.payload["meta"]["authenticated_command"]["source"] == "authenticated_api"
    assert decision.issued_at_ms == 1_700_000_000_000
    assert decision.expires_at_ms == 1_700_000_060_000


def test_authenticated_command_binding_is_deterministic_for_same_identity() -> None:
    first = _binding().signed_envelope(
        action="pricing.publish_offer",
        payload={"offer_id": "offer-1", "amount": 199},
        request_context=_context(),
        action_id="action-1",
    )
    second = _binding().signed_envelope(
        action="pricing.publish_offer",
        payload={"amount": 199, "offer_id": "offer-1"},
        request_context=_context(),
        action_id="action-1",
    )

    assert second.decision.decision_id == first.decision.decision_id
    assert second.decision.state_hash == first.decision.state_hash
    assert second.payload_hash == first.payload_hash
    assert second.signature == first.signature


def test_authenticated_command_binding_fails_closed_without_principal_proof() -> None:
    context = RequestContext(
        request_id="request-1",
        tenant_id="tenant-a",
        actor_id="actor-a",
    )
    with pytest.raises(DecisionRouteViolation, match="principal proof"):
        _binding().signed_envelope(
            action="pricing.publish_offer",
            payload={},
            request_context=context,
            action_id="action-1",
        )


def test_authenticated_binding_has_strict_schema_and_cannot_take_untrusted_role_or_run_identity() -> None:
    from core.actions.catalog import build_catalog

    context = _context().with_metadata(principal_roles=("owner",), authenticated_business_id="business-a")
    env = _binding().signed_envelope(
        action="set_user_setting@v1",
        payload={"user_id": "actor-a", "key": "timezone", "value": "Europe/Moscow",
                 "tenant_id": "evil", "actor_id": "evil", "role_ids": ["system"],
                 "run_id": "some-other-run", "subject": "spoofed",
                 "meta": {"actor_id": "evil", "role_ids": ["system"], "action_category": "safe_read"}},
        request_context=context, action_id="action-1",
    )
    from runtime.enforcement.signature_gate import verify_signature_and_integrity
    verify_signature_and_integrity(env=env, keyring=_binding().keyring, schemas=__import__("runtime.actions", fromlist=["build_schema_registry"]).build_schema_registry(), expected_issuer_id=EXPECTED_ISSUER_ID, supported_envelope_version=1,max_replay_ms=60000,ttl_skew_ms=0,now_ms=env.decision.issued_at_ms)
    body = env.decision.payload
    build_catalog()["set_user_setting@v1"].schema.validate(body)
    assert body["tenant_id"] == "tenant-a"
    assert body["actor_id"] == "actor-a"
    assert body["business_id"] == "business-a"
    assert body["meta"]["actor_id"] == "actor-a"
    assert body["meta"]["role_ids"] == ["owner"]
    assert body["meta"]["authenticated_command"]["subject"] == "subject-a"
    assert "action_category" not in body["meta"] and "run_id" not in body
    assert env.decision.decision_id == "api-command:tenant-a:action-1"
    with pytest.raises(DecisionRouteViolation, match="business scope"):
        _binding().signed_envelope(action="set_user_setting@v1", payload={"business_id": "business-b"},
                                   request_context=context, action_id="action-2")


def test_api_decision_id_lease_keeps_durable_identity_and_safe_isolation_slot() -> None:
    from tenancy.tenant_policy_store import InMemoryTenantPolicyStore, build_default_tenant_policy_bundle
    from tenancy.tenant_runtime_isolation import TenantRuntimeIsolation

    store = InMemoryTenantPolicyStore()
    store.save(build_default_tenant_policy_bundle("tenant-a"))
    store.save(build_default_tenant_policy_bundle("tenant-b"))
    isolation = TenantRuntimeIsolation(policy_store=store)
    decision_id = "api-command:tenant-a:action-1"
    with isolation.bind_run(tenant_id="tenant-a", run_id=decision_id) as lease:
        assert lease.run_id == decision_id
        assert lease.slot_id.startswith("tenant/tenant-a/runtime/api-")
        assert ":" not in lease.slot_id.split("/")[-1]
        assert isolation.require_lease(tenant_id="tenant-a", run_id=decision_id) == lease
    assert isolation.inspect(tenant_id="tenant-a").active_runs == 0
    with pytest.raises(ValueError, match="forbidden character"):
        isolation.acquire(tenant_id="tenant-b", run_id=decision_id)
    with pytest.raises(ValueError, match="forbidden character"):
        isolation.acquire(tenant_id="tenant-a", run_id="../foreign")

def test_authenticated_archive_scope_uses_signed_tenant_even_on_global_backend(tmp_path):
    from observability.platform.decision_archive.sqlite_decision_archive import SqliteDecisionArchive

    env = _binding().signed_envelope(action="set_user_setting@v1", payload={
        "user_id": "actor-a", "key": "timezone", "value": "Europe/Moscow"},
        request_context=_context(), action_id="scope")
    path = str(tmp_path / "decisions.db")
    with SqliteDecisionArchive(path) as archive:
        archive.put(env)
        row = archive._db.fetchone("SELECT tenant_id, partition_key FROM decision_archive")
        assert tuple(row) == ("tenant-a", "decision_archive:tenant-a")
    with SqliteDecisionArchive(path, tenant_id="tenant-b") as archive:
        assert archive.get(env.decision.decision_id) is None
        with pytest.raises(RuntimeError, match="DECISION_ARCHIVE_SCOPE"):
            archive.put(env)
    with SqliteDecisionArchive(path, tenant_id="tenant-a") as archive:
        assert archive.get(env.decision.decision_id).signature == env.signature


def test_required_archive_writer_fails_closed_when_readback_missing():
    from application.decision_runtime.emission import archive_envelope

    env = _binding().signed_envelope(action="set_user_setting@v1", payload={
        "user_id": "actor-a", "key": "timezone", "value": "Europe/Moscow"},
        request_context=_context(), action_id="required")

    class Archive:
        def put(self, envelope):
            assert envelope is env

        def get(self, decision_id):
            return None

    with pytest.raises(RuntimeError, match="DECISION_ARCHIVE_READBACK"):
        archive_envelope(archive=Archive(), events=None, env=env,
                         decision_id=env.decision.decision_id, user_id="actor-a",
                         correlation_id=env.decision.correlation_id, required=True)
