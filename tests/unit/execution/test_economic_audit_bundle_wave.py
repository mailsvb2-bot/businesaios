from pathlib import Path

from execution.economic_audit_bundle import EconomicAuditBundleService
from observability.economic_metrics_store import JsonlEconomicMetricsStore


def test_economic_audit_bundle_exports_and_imports_metrics_rows(tmp_path: Path) -> None:
    metrics_store = JsonlEconomicMetricsStore(tmp_path / 'metrics.jsonl')
    metrics_store.upsert_payload({'snapshot_id': 'snap-1', 'counters': {'economic.budget_guard.total': 2.0}})

    service = EconomicAuditBundleService()
    bundle = service.build_bundle(
        bundle_id='bundle-1',
        feedback_rows=(),
        roi_rows=(),
        snapshot_rows=(),
        trace_rows=(),
        metrics_rows=[row.to_dict() for row in metrics_store.list_rows()],
        audit_summary={'restart_resume_consistent': True},
    )
    path = tmp_path / 'bundle.json'
    service.export_json(bundle=bundle, path=path)
    imported = service.import_json(path=path)
    assert imported.bundle_id == 'bundle-1'
    assert imported.payload['metrics_rows'][0]['snapshot_id'] == 'snap-1'
    assert imported.payload['audit_summary']['restart_resume_consistent'] is True


def test_metrics_store_normalization_and_persistence_parity(tmp_path):
    import pytest

    from observability.economic_metrics_store import InMemoryEconomicMetricsStore, NoOpEconomicMetricsStore

    noop = NoOpEconomicMetricsStore()
    memory = InMemoryEconomicMetricsStore()
    journal = JsonlEconomicMetricsStore(tmp_path / "parity.jsonl")
    stores = (noop, memory, journal)
    payloads = (
        {"snapshot_id": "first", "counters": {"a": 2, "b": "3.5"}, "metadata": {"source": "synthetic"}},
        {"snapshot_id": "second", "counters": {}, "metadata": {"quality": "malformed"}},
        {"snapshot_id": "first", "counters": {"a": 4}, "metadata": {"quality": {"corrupted": True, "validation_reason": "test"}}},
    )
    for payload in payloads:
        rows = [store.upsert_payload(payload) for store in stores]
        assert rows[0] == rows[1] == rows[2]
    assert noop.list_rows() == ()
    assert memory.list_rows() == journal.list_rows() == JsonlEconomicMetricsStore(journal.path).list_rows()
    first, second = memory.list_rows()
    assert first.snapshot_id == "first" and first.counters == {"a": 4.0}
    assert first.metadata["quality"] == {"corrupted": True, "quarantined": False, "validation_reason": "test"}
    assert second.metadata["quality"] == {"corrupted": False, "quarantined": False, "validation_reason": ""}
    for store in stores:
        with pytest.raises(ValueError):
            store.upsert_payload({"counters": {"invalid": "not-a-number"}})
