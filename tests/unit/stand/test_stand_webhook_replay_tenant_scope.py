"""Stand finding: with the production store (key_prefix='__raw_scoped_key__') the webhook replay record was keyed by
the raw provider event id only, so the same event id arriving for another business raised
'idempotency key tuple mismatch' (HTTP 500) instead of being processed independently."""
from __future__ import annotations

from application.business_autonomy.provider_catalog import provider_map
from reliability.distributed_idempotency_backend import DistributedIdempotencyStore
from runtime.business_autonomy.provider_webhook_replay_guard import ProviderWebhookReplayGuard
from runtime.platform.business_autonomy_sqlite_distributed_state import (
    SQLiteDistributedCompareAndSwap,
    SQLiteDistributedSequenceStore,
    SQLiteStateDatabase,
)


def _guard(tmp_path):
    database = SQLiteStateDatabase(tmp_path / "state.sqlite3")
    store = DistributedIdempotencyStore(cas=SQLiteDistributedCompareAndSwap(database, scope="idempotency_records"),
                                        sequence=SQLiteDistributedSequenceStore(database), key_prefix="__raw_scoped_key__")
    return ProviderWebhookReplayGuard(store)


def test_same_provider_event_id_in_two_businesses_is_independent_and_replay_still_rejected(tmp_path):
    guard, provider = _guard(tmp_path), provider_map()["vk_messaging"]
    a = dict(provider=provider, tenant_id="tenant-a", business_id="biz-a", event_key="vk-evt-3", payload_digest="a" * 64)
    b = dict(provider=provider, tenant_id="tenant-b", business_id="biz-b", event_key="vk-evt-3", payload_digest="b" * 64)
    assert guard.reserve_event(**a).accepted is True
    assert guard.reserve_event(**b).accepted is True  # raised ValueError('idempotency key tuple mismatch') before the fix
    assert guard.reserve_event(**a).accepted is False
    assert guard.reserve_event(**b).accepted is False
