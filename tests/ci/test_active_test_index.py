from __future__ import annotations

from scripts.ci.integrity.active_test_index import build_active_test_index


def test_active_test_index_reports_core_architecture_locks() -> None:
    index = build_active_test_index()
    by_id = {item.risk_id: item for item in index.risks}

    assert by_id["P0_NO_SECOND_BRAIN"].test_files_found
    assert by_id["P0_NO_SECOND_BRAIN"].active_gates
    assert by_id["P0_NO_SECOND_BRAIN"].status == "active"

    checks = {
        "P0_SINGLE_DECISIONCORE": "tests/lock/test_boot_decision_core_singleton_lock.py",
        "P0_SINGLE_PATH": "tests/lock/test_decision_singleton_execution_path_lock.py",
        "P1_ADMIN_SURFACE": "tests/test_platform_control_center_service.py",
    }
    for key, path in checks.items():
        assert "full" in by_id[key].active_gates
        assert path in by_id[key].files_by_step["unit-tests"]
        assert by_id[key].status == "active"


def test_active_test_index_serializes_to_json_shape() -> None:
    payload = build_active_test_index().to_json()

    assert payload["inventory"]["total_test_files"] > 0
    assert payload["inventory"]["all_tests_gate_present"] is True
    assert payload["risks"]
    assert {"risk_id", "test_files_found", "active_gates", "active_steps", "status"} <= set(payload["risks"][0])


def test_selection_follows_suite_boundaries_and_plans(monkeypatch) -> None:
    from scripts.ci.integrity import active_test_index as index

    monkeypatch.setattr(index, "_test_inventory", lambda: {
        "tests/unit/test_admin.py": "DecisionCore",
        "tests/unit_shadow/test_admin.py": "DecisionCore",
    })
    monkeypatch.setattr(index, "_gate_plan_steps", lambda: {"full": ("unit-tests",), "fast": ("lock-tests",)})
    risks = {item.risk_id: item for item in index.build_active_test_index().risks}
    for key in ("P0_SINGLE_DECISIONCORE", "P1_ADMIN_SURFACE"):
        assert risks[key].active_gates == ["full"]
        assert risks[key].files_by_step == {"unit-tests": ["tests/unit/test_admin.py"]}
    monkeypatch.setattr(index, "_gate_plan_steps", lambda: {"full": ("doctor-check",)})
    risk = next(r for r in index.build_active_test_index().risks if r.risk_id == "P0_SINGLE_DECISIONCORE")
    assert risk.status == "tests_found_but_no_active_gate_detected"
