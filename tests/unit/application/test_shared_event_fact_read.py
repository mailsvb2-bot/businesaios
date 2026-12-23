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
    assert rows.requests == [{'tenant_id': 'tenant-a', 'start_ms': 0, 'event_type': BUSINESS_FACT_EVENT_TYPE}]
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
