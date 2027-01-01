"""Concurrent signed proof environments never share persistent safety state."""
from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment


def test_isolated_runtime_safety_environment_shares_only_own_proof(monkeypatch, tmp_path):
    from core.safety.controls.circuit_breaker.models import CircuitBreakerState
    from runtime.safety.persistence import build_persistent_safety_stores

    monkeypatch.setenv("BUSINESAIOS_SAFETY_DATA_DIR", str(tmp_path / "ambient"))
    env_first = _clean_test_environment(tmp_path / "first")
    env_second = _clean_test_environment(tmp_path / "second")
    assert env_first["BUSINESAIOS_SAFETY_DATA_DIR"] == str(tmp_path / "first" / "safety")
    assert env_second["BUSINESAIOS_SAFETY_DATA_DIR"] == str(tmp_path / "second" / "safety")
    monkeypatch.setenv("BUSINESAIOS_SAFETY_DATA_DIR", env_first["BUSINESAIOS_SAFETY_DATA_DIR"])
    parent = build_persistent_safety_stores(repetition_threshold=3).circuit_breaker_store
    parent.put(CircuitBreakerState(key="proof-key", consecutive_failures=4, opened=True))
    worker = build_persistent_safety_stores(repetition_threshold=3).circuit_breaker_store
    assert worker.get("proof-key").opened
    monkeypatch.setenv("BUSINESAIOS_SAFETY_DATA_DIR", env_second["BUSINESAIOS_SAFETY_DATA_DIR"])
    independent = build_persistent_safety_stores(repetition_threshold=3).circuit_breaker_store
    assert not independent.get("proof-key").opened
    assert independent.get("proof-key").consecutive_failures == 0
    assert parent.get("proof-key").opened
    assert not (tmp_path / "ambient").exists()
