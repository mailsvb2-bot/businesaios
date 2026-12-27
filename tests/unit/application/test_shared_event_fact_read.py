import pytest

from application.ontology import read_event_fact_rows
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE


class FactRows:
    def __init__(self, rows):
        self.rows = rows
        self.requests = []

    def iter_events(self, **scope):
        self.requests.append(scope)
        return iter(self.rows)


def event(identity, *, business='business-a', entity='entity-a', fact='unit.created', source='canonical', time=10, observed=10):
    return {'event_id': identity, 'timestamp_ms': 100, 'source': source, 'payload': {
        'business_id': business, 'entity_id': entity, 'fact_type': fact,
        'event_time_ms': time, 'observed_at_ms': observed, 'payload': {'id': identity},
    }}


def test_shared_chronology_preserves_scope_type_timestamp_and_durable_append_tiebreak():
    rows = FactRows([
        event('z', time=20), event('foreign', business='business-b'),
        event('other-type', fact='other.created'), event('other-entity', entity='entity-b'),
        event('a', time=20), event('first', time=10), event('latest', time=20, observed=30),
    ])
    result = read_event_fact_rows(rows, tenant_id='tenant-a', business_id='business-a',
                                  fact_types=frozenset({'unit.created'}), entity_id='entity-a')
    assert rows.requests == [{'tenant_id': 'tenant-a', 'start_ms': 0, 'end_ms': 2**63 - 1, 'event_type': BUSINESS_FACT_EVENT_TYPE, 'after_append_seq': 0}]
    assert [row['fact_id'] for row in result] == ['first', 'z', 'a', 'latest']
    assert [row['append_order'] for row in result] == [5, 0, 4, 6]
    assert result[1] == dict(fact_id='z', fact_type='unit.created', entity_id='entity-a',
                             event_time_ms=20, observed_at_ms=10, append_order=0, payload={'id': 'z'})


def test_shared_reader_does_not_weaken_strict_domain_source_contract():
    class DomainHistoryError(RuntimeError):
        pass

    rows = FactRows([event('outside', business='other', source='forged'),
                     event('foreign-entity', entity='other', source='forged'), event('good'),
                     event('bad', source='forged')])
    with pytest.raises(DomainHistoryError, match='noncanonical'):
        read_event_fact_rows(rows, tenant_id='tenant-a', business_id='business-a',
                             fact_types=frozenset({'unit.created'}), entity_id='entity-a',
                             source_contract=('canonical', DomainHistoryError, 'noncanonical'))
    rows.rows.pop()
    assert [row['fact_id'] for row in read_event_fact_rows(rows, tenant_id='tenant-a', business_id='business-a',
                         fact_types=frozenset({'unit.created'}), entity_id='entity-a',
                         source_contract=('canonical', DomainHistoryError, 'noncanonical'))] == ['good']


def test_append_ordered_strict_registries_preserve_business_source_check_before_entity_filter():
    from application.business_autonomy.registry import AgentIdentityHistoryInvariantViolation, AgentIdentityProjector
    from application.task.projector import DurableTaskHistoryInvariantViolation, DurableTaskProjector
    from runtime.messaging.conversation_registry import ConversationHistoryInvariantViolation, ConversationProjector
    from runtime.messaging.message_registry import MessageHistoryInvariantViolation, MessageProjector

    for projector, entity_key, fact, source, error in (
        (AgentIdentityProjector, 'agent_id', 'agent.registered', 'agent_identity_registry', AgentIdentityHistoryInvariantViolation),
        (ConversationProjector, 'conversation_id', 'conversation.created', 'conversation_registry', ConversationHistoryInvariantViolation),
        (MessageProjector, 'message_id', 'message.recorded', 'message_registry', MessageHistoryInvariantViolation),
        (DurableTaskProjector, 'task_id', 'task.created', 'durable_task_registry', DurableTaskHistoryInvariantViolation),
    ):
        outside = event('foreign-business', business='other', fact=fact, source='forged', time='invalid')
        unrelated = event('other-type', fact='unrelated', source='forged', time='invalid')
        invalid_other = event('other-entity', entity='other', fact=fact, source=source, time='invalid')
        good = event('good', fact=fact, source=source)
        store = FactRows([outside, unrelated, invalid_other, good])
        result = projector(store)._facts(tenant_id='tenant-a', business_id='business-a', **{entity_key: 'entity-a'})
        assert [row['fact_id'] for row in result] == ['good']
        # Even another entity in this business must never introduce a forged source.
        store.rows.insert(2, event('forged', entity='other', fact=fact, source='forged', time='invalid'))
        with pytest.raises(error):
            projector(store)._facts(tenant_id='tenant-a', business_id='business-a', **{entity_key: 'entity-a'})


def test_append_ordered_fact_projection_does_not_read_observed_timestamp_or_sort_by_event_time():
    from application.business_autonomy.registry import AgentIdentityProjector
    from runtime.messaging.conversation_registry import ConversationProjector
    from runtime.messaging.message_registry import MessageProjector

    for projector, entity_key, fact, source in (
        (AgentIdentityProjector, 'agent_id', 'agent.registered', 'agent_identity_registry'),
        (ConversationProjector, 'conversation_id', 'conversation.created', 'conversation_registry'),
        (MessageProjector, 'message_id', 'message.recorded', 'message_registry'),
    ):
        store = FactRows([event('later', fact=fact, source=source, time=300, observed='invalid'),
                         event('earlier', fact=fact, source=source, time=100, observed='invalid')])
        rows = projector(store)._facts(tenant_id='tenant-a', business_id='business-a', **{entity_key: 'entity-a'})
        assert store.requests[-1]['after_append_seq'] == 0
        assert [row['fact_id'] for row in rows] == ['later', 'earlier']
        assert all('observed_at_ms' not in row for row in rows)
        assert [row['append_order'] for row in rows] == [0, 1]
        assert rows[0]['payload'] == {'id': 'later'}


def test_person_projection_remains_payload_minimal_and_customer_projection_retains_extension_facts_and_tenant_scope():
    from application.person.projector import PersonProjector
    from crm.customer_registry import CustomerRegistry

    person = event('person', fact='person.created')
    person['payload']['payload'] = ['uninterpretable-by-design']
    rows = PersonProjector(FactRows([person]))._facts(tenant_id='tenant-a', business_id='business-a')
    assert rows == [{'fact_id': 'person', 'fact_type': 'person.created', 'entity_id': 'entity-a',
                     'event_time_ms': 10, 'observed_at_ms': 10, 'append_order': 0}]

    customer = event('customer', fact='customer.future_extension')
    customer['correlation_id'] = 'correlation-42'
    store = FactRows([event('foreign', business='other', fact='customer.created'), customer,
                     event('wrong-type', fact='customerish.created')])
    rows = CustomerRegistry._read_facts(store, tenant_id=42, business_id='business-a')
    assert store.requests == [{'tenant_id': 42, 'start_ms': 0, 'end_ms': 2**63 - 1, 'event_type': BUSINESS_FACT_EVENT_TYPE, 'after_append_seq': 0}]
    assert rows == [{'fact_id': 'customer', 'fact_type': 'customer.future_extension', 'entity_id': 'entity-a',
                     'event_time_ms': 10, 'observed_at_ms': 10, 'append_order': 1,
                     'payload': {'id': 'customer'}, 'correlation_id': 'correlation-42'}]


def test_shared_registry_time_contract_preserves_clamp_strict_and_clock_semantics(monkeypatch):
    import time

    from application.ontology import clamp_event_fact_time_ms, require_event_fact_time_ms
    from application.person.registry import PersonRegistry
    from application.task.registry import DurableTaskRegistry
    from runtime.messaging.message_registry import MessageRegistry

    monkeypatch.setattr(time, 'time', lambda: 1.234)
    assert clamp_event_fact_time_ms(None) == PersonRegistry._time(None) == 1234
    assert require_event_fact_time_ms(None, error_message='negative') == DurableTaskRegistry._time(None) == 1234
    assert clamp_event_fact_time_ms(-12) == PersonRegistry._time(-12) == 0
    assert require_event_fact_time_ms(2.7, error_message='negative') == MessageRegistry._time(2.7) == 2
    for registry, expected in ((DurableTaskRegistry, 'task timestamp cannot be negative'),
                               (MessageRegistry, 'message timestamp cannot be negative')):
        with pytest.raises(ValueError, match=expected):
            registry._time(-1)
    monkeypatch.setattr(time, 'time', lambda: -1.25)
    assert PersonRegistry._time(None) == -1250  # exact previous clock behavior
    with pytest.raises(ValueError, match='task timestamp cannot be negative'):
        DurableTaskRegistry._time(None)
