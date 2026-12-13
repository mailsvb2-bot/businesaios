from lead_outcomes import LeadOutcomeRegistry
from runtime.platform.client_outcome_sqlite_core import SQLiteJsonRegistryBackend, _SQLiteOwner


def test_lead_outcomes_survive_registry_recreation_and_isolate_namespaces(tmp_path, monkeypatch):
    monkeypatch.setenv("BUSINESAIOS_CLIENT_OUTCOME_DB_PATH", str(tmp_path / "outcomes.sqlite3"))
    owner = _SQLiteOwner()
    first = LeadOutcomeRegistry(backend=SQLiteJsonRegistryBackend(namespace="lead_outcome:a", owner=owner))
    first.update("request", {"status": "delivered"})
    second = LeadOutcomeRegistry(backend=SQLiteJsonRegistryBackend(namespace="lead_outcome:a", owner=owner))
    second.update("request", {"converted": True})
    assert first.require("request") == {"status": "delivered", "converted": True}
    other = LeadOutcomeRegistry(backend=SQLiteJsonRegistryBackend(namespace="lead_outcome:b", owner=owner))
    assert not other.has("request")


def test_outcome_transition_is_atomic_and_retries_with_latest_row(tmp_path, monkeypatch):
    monkeypatch.setenv("BUSINESAIOS_CLIENT_OUTCOME_DB_PATH", str(tmp_path / "outcomes.sqlite3"))
    owner = _SQLiteOwner()
    backend = SQLiteJsonRegistryBackend(namespace="lead_outcome:a", owner=owner)
    registry = LeadOutcomeRegistry(backend=backend)
    registry.update("r", {"timeline": ["seed"], "status": "delivered"})
    original = backend.compare_and_replace
    attempts = []
    def conflict_once(key, expected, replacement):
        if not attempts:
            attempts.append(key)
            assert original(key, expected, {**expected, "timeline": ["seed", "contacted"]})
            return False
        return original(key, expected, replacement)
    monkeypatch.setattr(backend, "compare_and_replace", conflict_once)
    result = registry.mutate("r", lambda row: {**row, "converted": True, "status": "converted",
        "timeline": [*row["timeline"], "final"]})
    assert result == {"timeline": ["seed", "contacted", "final"], "status": "converted", "converted": True}
    assert registry.require("r") == result
