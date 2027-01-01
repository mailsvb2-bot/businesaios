from types import SimpleNamespace

import pytest

from application.lead import LeadProjector, LeadRegistry
from application.organization import OrganizationRegistry
from application.organization.projector import active_businesses
from contracts.lead import LeadLifecycleStatus
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime._internal.effects_domains import crm_projection as cp
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


class _Fx(cp.CrmProjectionEffectsMixin):
    def __init__(self, store, claims=None):
        self.event_store = store
        self.customer_registry = None
        self.message_registry = SimpleNamespace(_writer=SimpleNamespace(_claims=claims))
        self.emitted = []
        self.event_log = self

    def emit(self, **k):
        self.emitted.append(k)


def test_lazy_factory_reuses_event_store_paired_claims(monkeypatch):
    seen = []
    monkeypatch.setattr(cp, "build_bot_customer_registry", lambda s, c: seen.append((s, c)) or "REG")
    fx = _Fx("STORE", "CLAIMS")
    assert fx._crm_registry() == "REG"
    assert fx._crm_registry() == "REG"
    assert seen == [("STORE", "CLAIMS")]


def test_lazy_factory_failure_is_attempted_once(monkeypatch):
    calls = []

    def boom(s, c):
        calls.append(1)
        raise RuntimeError("x")

    monkeypatch.setattr(cp, "build_bot_customer_registry", boom)
    fx = _Fx("STORE")
    assert fx._crm_registry() is None
    assert fx._crm_registry() is None
    assert calls == [1]
    assert fx.emitted[0]["event_type"] == "crm_registry_unavailable"


def test_no_event_store_no_registry():
    assert _Fx(None)._crm_registry() is None


@pytest.fixture
def routed_lead_store(tmp_path):
    """Use the same canonical organization facts and EventStore read contract as the effect."""
    claims = InMemoryIdempotencyStore()
    with SqliteEventStore(str(tmp_path / "routed-lead-events.sqlite3")) as events:
        OrganizationRegistry(event_store=events, idempotency_store=claims).create(
            tenant_id="tenant-a", business_id="business-a", organization_id="org-a",
            idempotency_key="org:business-a", name="Business",
        )
        yield events, claims


def test_routed_owner_fixture_reads_canonical_organization_and_lead(routed_lead_store):
    events, claims = routed_lead_store
    scope = {"tenant_id": "tenant-a", "business_id": "business-a", "lead_id": "request-a"}
    assert active_businesses(events, tenant_id=scope["tenant_id"]) == {"business-a": "Business"}
    registry = LeadRegistry(event_store=events, idempotency_store=claims)
    created = registry.create(
        **scope, idempotency_key="demand-route:request-a", source="demand_route", status="new",
        event_metadata={"decision_id": "decision-a", "correlation_id": "correlation-a"},
    )
    restored = LeadProjector(events).get(**scope)
    assert restored == created
    assert restored.lifecycle_status is LeadLifecycleStatus.ACTIVE
    assert restored.source == "demand_route"


def test_routed_lead_requires_explicit_owner_and_never_uses_message_private_fields(monkeypatch, routed_lead_store):
    monkeypatch.setattr(cp, 'assert_called_from_executor', lambda: None)
    events, claims = routed_lead_store
    fx = _Fx(events, claims)
    fx.tenant_id = 'tenant-a'
    args = dict(decision_id='decision-a', correlation_id='correlation-a',
                tenant_id='tenant-a', business_id='business-a', request_id='request-a',
                idempotency_key='demand-route:request-a')
    assert fx.persist_routed_lead(**args)['reason'] == 'lead_storage_unavailable'
    calls = []
    fx.lead_registry = SimpleNamespace(create=lambda **kwargs: calls.append(kwargs) or SimpleNamespace(
        lifecycle_status=LeadLifecycleStatus.ACTIVE, lead_id='request-a',
        business_id='business-a', created_at_ms=123))
    assert fx.persist_routed_lead(**{**args, 'tenant_id': 'other'})['reason'] == 'lead_tenant_scope_invalid'
    assert fx.persist_routed_lead(**{**args, 'business_id': 'other'})['reason'] == 'lead_business_scope_invalid'
    assert not calls
    receipt = fx.persist_routed_lead(**args)
    assert receipt['status'] == 'delivered'
    assert receipt['delivered_at_ms'] == 123
    assert len(calls) == 1
    assert calls[0]['event_metadata'] == {'decision_id': 'decision-a', 'correlation_id': 'correlation-a'}
