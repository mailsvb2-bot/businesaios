from __future__ import annotations

import pytest

from application.business_discovery.ingress import (
    OwnerBusinessAssertion,
    OwnerBusinessAssertionIngress,
    ProviderBusinessObservationIngress,
)
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.business_autonomy.provider_runtime_audit import ProviderRuntimeAuditRecorder
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.state import StateSynthesisEngine
from runtime.state.state_snapshot_store import FileStateSnapshotStore
from storage.audit_store import InMemoryAuditStore
from storage.evidence_store import InMemoryEvidenceStore


def _runtime(tmp_path):
    events = MemoryEventStore()
    evidence = InMemoryEvidenceStore()
    state = StateSynthesisEngine(
        snapshot_store=FileStateSnapshotStore(tmp_path / "state")
    )
    idempotency = InMemoryIdempotencyStore()
    owner = OwnerBusinessAssertionIngress(
        event_store=events,
        evidence_store=evidence,
        state_engine=state,
        idempotency_store=idempotency,
    )
    provider = ProviderBusinessObservationIngress(
        event_store=events,
        evidence_store=evidence,
        state_engine=state,
    )
    audit = ProviderRuntimeAuditRecorder(
        audit_store=InMemoryAuditStore(),
        evidence_store=evidence,
    )
    return owner, provider, audit, state


def _owner_industry(owner: OwnerBusinessAssertionIngress, value: str = "medical_services") -> None:
    owner.ingest(
        assertion=OwnerBusinessAssertion(
            tenant_id="tenant-1",
            business_id="business-1",
            actor_id="owner-1",
            field_key="identity.industry",
            value=value,
            observed_at_ms=1_700_000_000_000,
        ),
        idempotency_key=f"owner-industry-{value}",
        recorded_at_ms=1_700_000_000_100,
    )


def _provider_evidence(
    audit: ProviderRuntimeAuditRecorder,
    *,
    value: str,
    mode: str = "live",
    business_id: str = "business-1",
):
    return audit.record_sync_run(
        tenant_id="tenant-1",
        business_id=business_id,
        provider_key="hubspot",
        operation="contact_sync",
        mode=mode,
        status="live_executed" if mode == "live" else "dry_run_ready",
        accepted=True,
        payload={},
        metadata={
            "business_observations": [
                {"field_key": "identity.industry", "value": value}
            ]
        },
    )


def test_provider_evidence_confirms_owner_assertion_through_canonical_state(tmp_path) -> None:
    owner, provider, audit, state = _runtime(tmp_path)
    _owner_industry(owner)
    refs = _provider_evidence(audit, value="medical_services")

    result = provider.reconcile(
        tenant_id="tenant-1",
        business_id="business-1",
        evidence_id=refs["evidence_id"],
    )

    assert result.verified_fields == ("identity.industry",)
    assert result.conflicted_fields == ()
    snapshot = state.snapshot_store.load_latest(
        tenant_id="tenant-1",
        business_id="business-1",
    )
    field = snapshot.fields["business.profile.industry"]
    assert field.value == "medical_services"
    assert field.source == "provider:hubspot"
    assert field.conflict is False
    assert field.meta["epistemic_status"] == "VERIFIED"
    assert field.meta["observation_role"] == "PROVIDER_OBSERVED"
    assert [item.evidence_id for item in field.evidence_refs] == [refs["evidence_id"]]


def test_provider_evidence_conflict_remains_visible_and_provider_evidence_wins(tmp_path) -> None:
    owner, provider, audit, state = _runtime(tmp_path)
    _owner_industry(owner)
    refs = _provider_evidence(audit, value="retail")

    result = provider.reconcile(
        tenant_id="tenant-1",
        business_id="business-1",
        evidence_id=refs["evidence_id"],
    )

    assert result.verified_fields == ()
    assert result.conflicted_fields == ("identity.industry",)
    snapshot = state.snapshot_store.load_latest(
        tenant_id="tenant-1",
        business_id="business-1",
    )
    field = snapshot.fields["business.profile.industry"]
    assert field.value == "retail"
    assert field.source == "provider:hubspot"
    assert field.conflict is True
    assert field.meta["epistemic_status"] == "CONFLICTED"
    conflict = next(
        item for item in snapshot.conflicts if item.field_path == "business.profile.industry"
    )
    assert set(conflict.candidate_sources) == {
        "business_discovery.owner_assertion",
        "provider:hubspot",
    }
    assert refs["evidence_id"] in conflict.resolution_evidence_refs


def test_provider_evidence_replay_is_idempotent(tmp_path) -> None:
    owner, provider, audit, _ = _runtime(tmp_path)
    _owner_industry(owner)
    refs = _provider_evidence(audit, value="medical_services")

    first = provider.reconcile(
        tenant_id="tenant-1",
        business_id="business-1",
        evidence_id=refs["evidence_id"],
    )
    replay = provider.reconcile(
        tenant_id="tenant-1",
        business_id="business-1",
        evidence_id=refs["evidence_id"],
    )

    assert replay.replayed is True
    assert replay.state_id == first.state_id


def test_provider_reconciliation_rejects_dry_run_and_cross_business_evidence(tmp_path) -> None:
    _, provider, audit, _ = _runtime(tmp_path)
    dry_run = _provider_evidence(audit, value="medical_services", mode="dry_run")
    with pytest.raises(ValueError, match="requires live provider evidence"):
        provider.reconcile(
            tenant_id="tenant-1",
            business_id="business-1",
            evidence_id=dry_run["evidence_id"],
        )

    other = _provider_evidence(
        audit,
        value="medical_services",
        business_id="business-other",
    )
    with pytest.raises(LookupError, match="provider evidence not found"):
        provider.reconcile(
            tenant_id="tenant-1",
            business_id="business-1",
            evidence_id=other["evidence_id"],
        )


def test_provider_reconciliation_rejects_unbound_provider_payload(tmp_path) -> None:
    _, provider, audit, _ = _runtime(tmp_path)
    refs = audit.record_sync_run(
        tenant_id="tenant-1",
        business_id="business-1",
        provider_key="hubspot",
        operation="contact_sync",
        mode="live",
        status="live_executed",
        accepted=True,
        payload={},
        metadata={},
    )

    with pytest.raises(ValueError, match="no canonical business observations"):
        provider.reconcile(
            tenant_id="tenant-1",
            business_id="business-1",
            evidence_id=refs["evidence_id"],
        )


def test_provider_replay_survives_owner_and_generic_synthesis_without_rewriting(tmp_path):
    from runtime.state import StateSynthesisRequest
    from runtime.state.state_contract import PROVIDER_EVIDENCE_IDS_META

    owner, provider, audit, state = _runtime(tmp_path)
    _owner_industry(owner)
    evidence_id = _provider_evidence(audit, value="retail")["evidence_id"]
    scope = {"tenant_id": "tenant-1", "business_id": "business-1"}
    first = provider.reconcile(**scope, evidence_id=evidence_id)
    assert first.conflicted_fields == ("identity.industry",)
    prior = state.snapshot_store.load_latest(**scope)
    observed = prior.synthesized_at_ms + 1
    owner.ingest(
        assertion=OwnerBusinessAssertion(**scope, actor_id="owner-1", field_key="identity.industry",
                                        value="retail", observed_at_ms=observed),
        idempotency_key="owner-correction", recorded_at_ms=observed,
    )
    current = state.snapshot_store.load_latest(**scope)
    assert tuple(current.meta[PROVIDER_EVIDENCE_IDS_META]) == (evidence_id,)
    assert current.state_id != first.state_id
    materialized = current.fields["business.profile.industry"]
    assert materialized.meta.get("provider_evidence_id") != evidence_id
    generic = state.synthesize(StateSynthesisRequest(
        **scope, now_ms=current.synthesized_at_ms + 1, observations=(),
        meta={"ingress": "unrelated-synthesis"},
    ))
    assert tuple(generic.meta[PROVIDER_EVIDENCE_IDS_META]) == (evidence_id,)
    assert "fact_id" not in generic.meta
    persisted = state.snapshot_store.load_latest(**scope).to_dict()
    replay = provider.reconcile(**scope, evidence_id=evidence_id)
    assert replay.replayed is True and replay.state_id == generic.state_id
    assert replay.verified_fields == () and replay.conflicted_fields == ()
    assert state.snapshot_store.load_latest(**scope).to_dict() == persisted


def test_superseded_provider_evidence_replay_has_no_current_field_claim(tmp_path):
    owner, provider, audit, state = _runtime(tmp_path)
    scope = {"tenant_id": "tenant-1", "business_id": "business-1"}
    evidence_id = _provider_evidence(audit, value="medical_services")["evidence_id"]
    first = provider.reconcile(**scope, evidence_id=evidence_id)
    later_id = _provider_evidence(audit, value="retail")["evidence_id"]
    later = provider.reconcile(**scope, evidence_id=later_id)
    assert later.state_id != first.state_id
    current = state.snapshot_store.load_latest(**scope)
    # A provider conflict may preserve the old materialized evidence instead of selecting the new one.
    current_id = current.fields["business.profile.industry"].meta["provider_evidence_id"]
    old_id = later_id if current_id == evidence_id else evidence_id
    replay = provider.reconcile(**scope, evidence_id=old_id)
    assert replay.replayed and replay.state_id == current.state_id
    assert replay.observed_fields == ("identity.industry",)
    assert replay.verified_fields == () and replay.conflicted_fields == ()


def test_generic_synthesis_cannot_forge_applied_provider_evidence(tmp_path):
    from runtime.state import StateSynthesisRequest
    from runtime.state.state_contract import PROVIDER_EVIDENCE_IDS_META

    _, _, _, state = _runtime(tmp_path)
    scope = {"tenant_id": "tenant-1", "business_id": "business-1"}
    with pytest.raises(ValueError, match="require a new observation"):
        state.synthesize(StateSynthesisRequest(
            **scope, now_ms=1_700_000_000_000, observations=(),
            meta={PROVIDER_EVIDENCE_IDS_META: ("unobserved",)},
        ))
    assert state.snapshot_store.load_latest(**scope) is None


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_provider_reconcile_signed_owner_route_preserves_current_state(tmp_path, monkeypatch, backend):
    import os
    import time
    from urllib.parse import urlparse

    from fastapi.testclient import TestClient

    from bootstrap.http_boot_surface import build_http_boot_surface

    monkeypatch.chdir(tmp_path)
    for name in ("APP_PROFILE", "APP_ENV", "ENV"):
        monkeypatch.setenv(name, "api" if name == "APP_PROFILE" else "dev")
    for name, value in {
        "HOME": tmp_path, "BUSINESAIOS_HOME": tmp_path / "runtime",
        "XDG_CONFIG_HOME": tmp_path / "config", "APP_RUNTIME_DATA_DIR": tmp_path / "runtime",
        "BUSINESAIOS_DATA_DIR": tmp_path / "runtime", "DATA_DIR": tmp_path / "data",
        "BUSINESAIOS_API_KEY_STORE_PATH": tmp_path / "api_keys.json",
        "BUSINESAIOS_TENANT_REGISTRY_PATH": tmp_path / "tenant_registry.json",
        "API_CONTROL_PLANE_API_KEY_PEPPER": "provider-replay-proof",
        "BUSINESAIOS_ALLOW_NETWORK": "0",
    }.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("STORAGE_BACKEND", backend)
    if backend == "postgres":
        dsn = os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
        monkeypatch.setenv("POSTGRES_DSN", dsn)
        monkeypatch.setenv("BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE", "1")
    surface = build_http_boot_surface()
    assert type(surface.dependency_container.canonical_business_event_store()).__name__ == (
        "PostgresEventStore" if backend == "postgres" else "SqliteEventStore"
    )
    audit = ProviderRuntimeAuditRecorder(audit_store=InMemoryAuditStore(),
        evidence_store=surface.dependency_container.canonical_evidence_store())
    base = "/business-workspace/discovery"
    with TestClient(surface.http_app, base_url="https://testserver") as client:
        def onboarding(label):
            r = client.post("/public-site/cta/start", json={
                "business_name": label, "industry": "services", "city": "Test",
                "goal": "growth", "selected_providers": [], "autonomy_mode": "advisor",
            })
            assert r.status_code == 200, r.text
            return r.json()

        owner, other = onboarding("Provider Replay Owner"), onboarding("Separate Provider Replay Owner")
        headers = {"X-API-Key": owner["owner_session"]["api_key"]}
        foreign = {"X-API-Key": other["owner_session"]["api_key"]}
        def assertion(value, key):
            r = client.post(base + "/assertions", headers={**headers, "X-Idempotency-Key": key},
                json={"field_key": "identity.industry", "value": value, "observed_at_ms": int(time.time()*1000)})
            assert r.status_code == 200, r.text
            return r.json()

        assertion("medical_services", "initial-provider-replay-owner")
        refs = audit.record_sync_run(tenant_id=owner["tenant_id"], business_id=owner["business_id"],
            provider_key="hubspot", operation="contact_sync", mode="live", status="live_executed",
            accepted=True, payload={}, metadata={"business_observations": [{"field_key": "identity.industry", "value": "retail"}]})
        reconcile = f'{base}/provider-evidence/{refs["evidence_id"]}/reconcile'
        assert client.post(reconcile, headers=foreign).status_code == 404
        first = client.post(reconcile, headers=headers)
        assert first.status_code == 200, first.text
        assert first.json()["provider_reconciliation"]["conflicted_fields"] == ["identity.industry"]
        time.sleep(0.02)
        correction = assertion("retail", "corrected-provider-replay-owner")
        current = client.get(base, headers=headers).json()
        assert current["state_id"] == correction["state_id"] != first.json()["state_id"]
        replay = client.post(reconcile, headers=headers)
        assert replay.status_code == 200, replay.text
        assert replay.json()["provider_reconciliation"] == {
            "evidence_id": refs["evidence_id"], "state_id": current["state_id"],
            "observed_fields": ["identity.industry"], "verified_fields": [], "conflicted_fields": [], "replayed": True,
        }
        assert client.get(base, headers=headers).json() == current
        assert client.post(reconcile, headers=foreign).status_code == 404
