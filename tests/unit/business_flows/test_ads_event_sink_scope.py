from __future__ import annotations

import pytest

from core.events.log import EventLog
from core.growth import event_sink
from runtime.platform.event_store.memory_event_store import MemoryEventStore


def _emit(sink, tenant):
    sink.emit(tenant_id=tenant, user_id='owner', event_type='ads_guardrails_block', payload={'campaign_id': 'example'})


def test_event_sink_writes_exact_requested_tenant_without_default_cross_tenant_write():
    store = MemoryEventStore()
    sink = event_sink.EventLogSink(store, EventLog(store, tenant='tenant-a'))
    _emit(sink, 'tenant-b')
    _emit(sink, 'tenant-a')
    assert [row['tenant_id'] for row in store] == ['tenant-b', 'tenant-a']
    assert all(row['payload']['campaign_id'] == 'example' for row in store)


def test_scope_construction_failure_propagates_without_fallback_emit(monkeypatch):
    store = MemoryEventStore()
    sink = event_sink.EventLogSink(store, EventLog(store, tenant='tenant-a'))

    def fail_scope(*args, **kwargs):
        raise RuntimeError('scope unavailable')

    monkeypatch.setattr(event_sink, 'EventLog', fail_scope)
    with pytest.raises(RuntimeError, match='scope unavailable'):
        _emit(sink, 'tenant-b')
    assert not store


@pytest.mark.parametrize('bad_id', ['tenant/a', 'tenant\\a', 'legacy', 'default', ''])
def test_scope_normalization_cannot_write_into_different_tenant(bad_id):
    store = MemoryEventStore()
    sink = event_sink.EventLogSink(store, EventLog(store, tenant='tenant_a'))
    with pytest.raises((ValueError, PermissionError)):
        _emit(sink, bad_id)
    assert not store


def test_scoped_ads_receipts_are_isolated_after_sqlite_restart(tmp_path):
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    path = str(tmp_path / 'ads-event-scope.sqlite')
    with SqliteEventStore(path) as store:
        sink = event_sink.EventLogSink(store, EventLog(store, tenant='tenant-a'))
        _emit(sink, 'tenant-b')
        with pytest.raises(PermissionError):
            _emit(sink, 'tenant/a')
    with SqliteEventStore(path) as reopened:
        assert list(reopened.iter_events(tenant_id='tenant-a')) == []
        assert list(reopened.iter_events(tenant_id='tenant_a')) == []
        events = list(reopened.iter_events(tenant_id='tenant-b'))
        assert len(events) == 1 and events[0]['payload']['campaign_id'] == 'example'
