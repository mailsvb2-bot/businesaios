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
