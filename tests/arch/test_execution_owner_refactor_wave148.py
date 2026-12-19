from pathlib import Path


def test_closed_loop_orchestrator_uses_economic_state_owner() -> None:
    source = Path("execution/closed_loop_orchestrator.py").read_text(encoding="utf-8")
    support = Path("execution/closed_loop_orchestrator_support.py").read_text(encoding="utf-8")
    assert "from execution.closed_loop_economic_state import (" in support
    assert "from execution.closed_loop_orchestrator_support import (" in source
    for name in ("stable_reliability_trace", "economic_event_id", "apply_economic_history_to_state"):
        assert f"{name} as _{name}" in support
        assert f"def _{name}(" not in support
        assert f"_{name}(" in source


def test_business_operating_memory_uses_store_support_owner() -> None:
    source = Path("application/memory/business_operating_memory.py").read_text(encoding="utf-8")
    assert "from execution.business_memory_store_support import (" in source
    assert "return _migrate_business_memory_payload_owner(payload, policy=policy)" in source
    assert "return _run_record_from_row_owner(row, policy=policy)" in source
    assert "return _signal_record_from_row_owner(row, policy=policy)" in source
