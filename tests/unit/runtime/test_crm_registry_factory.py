from types import SimpleNamespace

from runtime._internal.effects_domains import crm_projection as cp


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


def test_routed_lead_requires_explicit_owner_and_never_uses_message_private_fields(monkeypatch):
    from application.organization import registry as organizations
    from contracts.lead import LeadLifecycleStatus

    monkeypatch.setattr(cp, 'assert_called_from_executor', lambda: None)
    fx = _Fx('STORE', 'CLAIMS')
    fx.tenant_id = 'tenant-a'
    args = dict(decision_id='decision-a', correlation_id='correlation-a',
                tenant_id='tenant-a', business_id='business-a', request_id='request-a',
                idempotency_key='demand-route:request-a')
    assert fx.persist_routed_lead(**args)['reason'] == 'lead_storage_unavailable'
    calls = []
    fx.lead_registry = SimpleNamespace(create=lambda **kwargs: calls.append(kwargs) or SimpleNamespace(
        lifecycle_status=LeadLifecycleStatus.ACTIVE, lead_id='request-a',
        business_id='business-a', created_at_ms=123))
    monkeypatch.setattr(organizations, 'active_businesses', lambda store, *, tenant_id: {'business-a': 'Business'})
    assert fx.persist_routed_lead(**{**args, 'tenant_id': 'other'})['reason'] == 'lead_tenant_scope_invalid'
    assert fx.persist_routed_lead(**{**args, 'business_id': 'other'})['reason'] == 'lead_business_scope_invalid'
    assert not calls
    receipt = fx.persist_routed_lead(**args)
    assert receipt['status'] == 'delivered'
    assert receipt['delivered_at_ms'] == 123
    assert len(calls) == 1
    assert calls[0]['event_metadata'] == {'decision_id': 'decision-a', 'correlation_id': 'correlation-a'}
