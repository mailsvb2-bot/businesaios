from __future__ import annotations

from application.admin.platform_control_center_service import (
    PLATFORM_ADMIN_RUNTIME_MODE,
    PlatformControlCenterService,
)


def test_platform_control_center_reports_advisory_not_live_ready(tmp_path):
    service = PlatformControlCenterService.for_repo(tmp_path)

    overview = service.build_overview(tenant_id="tenant-demo", business_id="biz-demo")
    widget_runtime = service.build_widget_runtime(tenant_id="tenant-demo", business_id="biz-demo")
    stop_conditions = service.build_stop_conditions()

    assert overview["runtime_mode"] == PLATFORM_ADMIN_RUNTIME_MODE == "read_only_advisory"
    assert overview["canon_status"]["production_ready"] is False
    assert widget_runtime["live_ready"] is False
    assert widget_runtime["runtime"] == "read_only_advisory"
    assert stop_conditions["status"] == "not_closed"
    assert {row["state"] for row in stop_conditions["rows"]} == {"open"}


def test_platform_control_center_does_not_emit_fake_remediation_patch(tmp_path):
    service = PlatformControlCenterService.for_repo(tmp_path)

    source = tmp_path / "application/admin/platform_control_center_service.py"
    source.parent.mkdir(parents=True)
    source.write_text("x = 1\n", encoding="utf-8")
    result = service.build_remediation_run(
        file_path="application/admin/platform_control_center_service.py",
        risk_type="static_optimism",
    )

    assert result["status"] == "manual_review_required"
    assert result["patch_code"] is None
    assert "pretend" in result["reason"]


def test_snapshot_and_maturity_surfaces_do_not_claim_unwired_proof(tmp_path):
    service = PlatformControlCenterService.for_repo(tmp_path)

    diff = service.build_snapshot_diff_view(tenant_id="tenant-demo")
    trends = service.build_maturity_trends(tenant_id="tenant-demo")
    risk_diff = service.build_risk_diff(tenant_id="tenant-demo")

    assert diff["snapshot_available"] is False
    assert diff["changed_files"] is None
    assert trends["trend_available"] is False
    assert trends["maturity_trend_rows"][0]["maturity"] is None
    assert risk_diff["snapshot_available"] is False
    assert "unavailable" in risk_diff["summary"]


def test_real_source_findings_reach_admin_and_never_emit_fake_patch(tmp_path):
    import pytest

    block = tmp_path / "engine"
    block.mkdir()
    source = block / "owner.py"
    source.write_text("x = 1\n" * 710, encoding="utf-8")
    service = PlatformControlCenterService.for_repo(tmp_path)
    overview = service.build_overview(tenant_id="t", business_id="b")
    assert overview["graphs"]["source"] == "representative_scan"
    assert overview["risk_rows"][0]["file_path"] == "engine/owner.py"
    assert overview["risk_rows"][0]["risk_type"] == "god_module_pressure"
    assert overview["remediation_rows"][0]["file_path"] == "engine/owner.py"
    assert overview["patch_suggestions"][0]["patch_code"] is None
    assert service.build_remediation_run(file_path="engine/owner.py", risk_type="god_module_pressure")["status"] == "manual_review_required"
    with pytest.raises(ValueError):
        service.build_file_passport(file_path="../outside.py")
    source.write_text("x = 1\n", encoding="utf-8")
    assert service.build_risk_registry()["count"] == 0


def test_engineering_evidence_rejects_tampering(tmp_path):
    import hashlib
    import json

    from application.admin.platform_control_center.remediation_workflow_assembler import RemediationWorkflowAssembler

    assembler = RemediationWorkflowAssembler(tmp_path)
    assert assembler.engineering_evidence()["status"] == "unavailable"
    root = tmp_path / "artifacts/ci/ruff_debt_reduction"
    root.mkdir(parents=True)
    patch = b"diff --git a/a.py b/a.py\n"
    base = "a" * 40
    (root / "verified.patch").write_bytes(patch)
    (root / "verified_base.txt").write_text(base)
    (root / "verified_evidence.json").write_text(json.dumps({
        "schema": "engineering_repair.v1", "status": "verified_candidate",
        "base_sha": base, "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "gate": "full", "gate_returncode": 0, "before": 3, "after": 1,
        "applied_to_source": False,
    }))
    result = assembler.engineering_evidence()
    assert result["status"] == "verified_candidate"
    assert result["applied_to_source"] is False
    assert result["current_head_verified"] is False
    assert "patch" not in result
    assert PlatformControlCenterService.for_repo(tmp_path).build_overview(
        tenant_id="t", business_id="b")["engineering_evidence"] == result
    (root / "verified.patch").write_bytes(patch + b"tampered")
    assert assembler.engineering_evidence()["status"] == "unavailable"


def test_repair_verifies_diagnostics_per_file_and_rule(tmp_path):
    import pytest

    from scripts.maintenance.reduce_ruff_debt import verify_diagnostic_reduction

    before = [{"filename": str(tmp_path / "a.py"), "code": "F541"}] * 2
    after = before[:1]
    assert verify_diagnostic_reduction(tmp_path, before, after) == [
        {"file": "a.py", "rule": "F541", "before": 2, "after": 1},
    ]
    with pytest.raises(RuntimeError, match="repair_new_diagnostics_rollback"):
        verify_diagnostic_reduction(tmp_path, before, [
            {"filename": str(tmp_path / "b.py"), "code": "F541"},
        ])
    with pytest.raises(RuntimeError, match="repair_no_diagnostic_reduction"):
        verify_diagnostic_reduction(tmp_path, before, before)
    with pytest.raises(RuntimeError, match="repair_diagnostic_outside_checkout"):
        verify_diagnostic_reduction(tmp_path, [
            {"filename": str(tmp_path.parent / "outside.py"), "code": "F541"},
        ], [])


def test_remediation_rejects_missing_and_outside_source(tmp_path):
    import pytest

    service = PlatformControlCenterService.for_repo(tmp_path)
    for path in ("missing.py", "../outside.py"):
        with pytest.raises(ValueError):
            service.build_remediation_workflow(file_path=path)
        with pytest.raises(ValueError):
            service.build_remediation_run(file_path=path)


def test_snapshot_capture_and_read_only_history(tmp_path):
    from runtime.business_autonomy.platform_admin_snapshot_store import FilePlatformAdminSnapshotStore
    from runtime.business_autonomy.sqlite_distributed_state import SQLiteDistributedDocumentStore, SQLiteStateDatabase

    root = tmp_path / "repo"
    root.mkdir()
    block = root / "engine"
    block.mkdir()
    source = block / "owner.py"
    source.write_text("x = 1\n" * 710, encoding="utf-8")
    store = FilePlatformAdminSnapshotStore(SQLiteDistributedDocumentStore(SQLiteStateDatabase(tmp_path / "state.db")))
    service = PlatformControlCenterService(repo_root=root, snapshot_store=store)
    service.capture_snapshot(tenant_id="t_1")
    source.write_text("x = 1\n", encoding="utf-8")
    assert service.build_risk_diff(tenant_id="t_1")["removed"] >= 1
    assert service.build_risk_trends(tenant_id="t_1")["trend_available"] is True
    assert service.build_risk_trends(tenant_id="ta1")["trend_available"] is False
    assert len(store.list_history(snapshot_name="t_1:latest")) == 1



def test_engineering_checkout_binding_uses_real_git_and_rejects_stale_base(tmp_path):
    import subprocess

    import pytest

    from scripts.ci.repository_sources import matches_verified_checkout

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True)

    try:
        git("init", "-q")
    except FileNotFoundError:
        pytest.skip("git unavailable")
    source = tmp_path / "source.py"
    source.write_text("x = 1\n", encoding="utf-8")
    git("add", "source.py")
    git("-c", "user.name=Proof", "-c", "user.email=proof@example.test", "commit", "-qm", "base")
    base = git("rev-parse", "HEAD").strip()
    source.write_text("x = 2\n", encoding="utf-8")
    patch = git("diff", "--binary", "HEAD", "--").encode("utf-8")
    assert not matches_verified_checkout(tmp_path, base=base, patch=patch, candidate_status="verified_candidate")
    git("add", "source.py")
    assert matches_verified_checkout(tmp_path, base=base, patch=patch, candidate_status="staged_candidate")
    assert not matches_verified_checkout(tmp_path, base=base, patch=patch + b"bad", candidate_status="staged_candidate")
    git("-c", "user.name=Proof", "-c", "user.email=proof@example.test", "commit", "-qm", "next")
    assert not matches_verified_checkout(tmp_path, base=base, patch=patch, candidate_status="verified_candidate")
    assert matches_verified_checkout(tmp_path, base=git("rev-parse", "HEAD").strip(), patch=patch, candidate_status="verified_candidate")


def test_overview_reuses_scan_for_persisted_risk_diff(tmp_path, monkeypatch):
    from runtime.business_autonomy.platform_admin_snapshot_store import FilePlatformAdminSnapshotStore
    from runtime.business_autonomy.sqlite_distributed_state import SQLiteDistributedDocumentStore, SQLiteStateDatabase

    root = tmp_path / "repo"
    root.mkdir()
    block = root / "engine"
    block.mkdir()
    source = block / "owner.py"
    source.write_text("x = 1\n" * 710, encoding="utf-8")
    store = FilePlatformAdminSnapshotStore(SQLiteDistributedDocumentStore(SQLiteStateDatabase(tmp_path / "state.db")))
    service = PlatformControlCenterService(repo_root=root, snapshot_store=store)
    service.capture_snapshot(tenant_id="t")
    source.write_text("x = 1\n", encoding="utf-8")
    original = PlatformControlCenterService._scan
    calls = []

    def counted(self):
        calls.append(self)
        return original(self)

    monkeypatch.setattr(PlatformControlCenterService, "_scan", counted)
    overview = service.build_overview(tenant_id="t", business_id="b")
    assert len(calls) == 1
    assert overview["risk_rows"] == []
    assert overview["risk_diff"]["removed"] >= 1


def test_shared_evidence_contract_rejects_non_reducing_and_tampered_candidates():
    from hashlib import sha256

    from scripts.ci.repository_sources import valid_engineering_evidence

    base = "a" * 40
    patch = b"diff --git a/a.py b/a.py\n"
    evidence = {"schema": "engineering_repair.v1", "status": "verified_candidate", "gate": "full",
                "gate_returncode": 0, "applied_to_source": False, "base_sha": base,
                "patch_sha256": sha256(patch).hexdigest(), "before": 3, "after": 1}
    assert valid_engineering_evidence(evidence, base=base, patch=patch)
    assert not valid_engineering_evidence({**evidence, "after": 3}, base=base, patch=patch)
    assert not valid_engineering_evidence(evidence, base=base, patch=patch + b"bad")
    assert not valid_engineering_evidence({**evidence, "gate_returncode": False}, base=base, patch=patch)
    assert not valid_engineering_evidence({**evidence, "status": []}, base=base, patch=patch)


def test_dependency_projection_reuses_existing_file_inventory(tmp_path, monkeypatch):
    from application.admin.platform_control_center.risk_projection_layer import RiskProjectionLayer

    for name in ("engine", "storage"):
        (tmp_path / name).mkdir()
    (tmp_path / "engine/owner.py").write_text("import storage\n", encoding="utf-8")
    (tmp_path / "storage/owner.py").write_text("x = 1\n", encoding="utf-8")
    projection = RiskProjectionLayer(tmp_path)
    _, files = projection.build_block_rows()
    expected = projection.build_dependency_rows()
    assert expected

    def unexpected_walk(*args):
        raise AssertionError("inventory must be reused")

    monkeypatch.setattr(RiskProjectionLayer, "_python_files", unexpected_walk)
    assert projection.build_dependency_rows(python_files=files) == expected

    import pytest

    with pytest.raises(ValueError, match="inventory path"):
        projection.build_dependency_rows(python_files=[{"path": "engine/../../outside.py", "block": "engine"}])


def test_heuristic_patch_owners_never_emit_executable_placeholder():
    from application.admin.platform_control_center.patch_suggestion_engine import PatchSuggestionEngine
    from application.admin.platform_control_center.support import RiskRecommendation

    risk = RiskRecommendation("engine/owner.py", "critical", "god_module_pressure", "large", "split", "owner")
    row = PatchSuggestionEngine().build_patch_suggestions([risk])[0]
    assert row["patch_code"] is None
    assert row["preview_mode"] == "advisory_only"
    assert row["patch_template"]

def test_repair_isolates_only_conflicting_files(tmp_path, monkeypatch):
    from scripts.maintenance import reduce_ruff_debt as repair

    calls = []
    def run(argv, *, cwd):
        calls.append((argv, cwd))
        return repair.CommandResult(tuple(argv), 0, "", "")

    monkeypatch.setattr(repair, "run_command", run)
    before = [{"filename": "good.py", "code": "I001"}, {"filename": "bad.py", "code": "UP017"}]
    after = [{"filename": "bad.py", "code": "F401"}]
    assert repair.isolate_conflicting_files(tmp_path, before, after) == ["bad.py"]
    assert calls == [(["git", "--literal-pathspecs", "restore", "--source=HEAD", "--worktree", "--", "bad.py"], tmp_path)]
    assert repair.verify_diagnostic_reduction(tmp_path, before, before[1:]) == [
        {"file": "good.py", "rule": "I001", "before": 1, "after": 0},
    ]


def test_rejected_repair_is_visible_without_verified_claim(tmp_path):
    import json

    root = tmp_path / "artifacts/ci/ruff_debt_reduction"
    root.mkdir(parents=True)
    (root / "repair_attempt.json").write_text(json.dumps({
        "schema": "engineering_attempt.v1", "status": "rejected", "base_sha": "a" * 40,
    }))
    overview = PlatformControlCenterService.for_repo(tmp_path).build_overview(tenant_id="t", business_id="b")
    assert overview["engineering_evidence"]["status"] == "rejected"
    assert overview["engineering_evidence"]["current_head_verified"] is False
    assert overview["engineering_evidence"]["applied_to_source"] is False
    assert any(card["value"] == "rejected" for card in overview["summary_cards"])


def test_compat_repair_profiles_delegate(monkeypatch):
    from scripts.maintenance import ruff_debt_factory_imports_compat as imports
    calls = []
    monkeypatch.setattr(imports, "repair_main", lambda argv: calls.append(argv) or 0)
    assert imports.main() == 0
    assert calls == [["--profile", "imports-compat", "--apply-safe-fixes", "--stage-verified-fixes", "--gate", "full"]]


def test_repair_lock_rejects_concurrent_writer(tmp_path):
    import pytest

    pytest.importorskip("fcntl")
    from scripts.maintenance.reduce_ruff_debt import repair_lock

    with repair_lock(tmp_path):
        with pytest.raises(RuntimeError, match="repair_already_running"), repair_lock(tmp_path):
            pass
    with repair_lock(tmp_path):
        pass


def test_deep_audit_detects_new_findings():
    from scripts.maintenance.reduce_ruff_debt import audit_findings

    before = {"canon": {"violations": []}, "integrity": {"findings": []}}
    after = {"canon": {"violations": [{"code": "X", "subject": "owner", "message": "new"}]}, "integrity": {"findings": []}}
    assert audit_findings(after) - audit_findings(before)
    assert not audit_findings(before) - audit_findings(after)


def test_deep_audit_stale_is_not_passed(tmp_path):
    import json

    root = tmp_path / "artifacts/ci/ruff_debt_reduction"
    root.mkdir(parents=True)
    (root / "engineering_current.json").write_text(json.dumps({
        "schema": "engineering_audit.v1", "base_sha": "a" * 40,
        "canon": {"passed": True}, "integrity": {"passed": True},
    }))
    overview = PlatformControlCenterService.for_repo(tmp_path).build_overview(tenant_id="t", business_id="b")
    assert overview["architecture_evidence"]["status"] == "stale"
    assert not overview["architecture_evidence"]["current_head_verified"]


def test_engineering_history_is_bounded_and_excludes_invalid_records(tmp_path):
    import json
    from scripts.maintenance.reduce_ruff_debt import record_cycle
    from application.admin.platform_control_center.remediation_workflow_assembler import RemediationWorkflowAssembler

    root = tmp_path / "artifacts/ci/ruff_debt_reduction"
    root.mkdir(parents=True)
    record_cycle(root, mode="audit", base_sha="a" * 40, status="passed")
    record_cycle(root, mode="repair", base_sha="a" * 40, status="no_changes_required")
    (root / "history" / "bad.json").write_text(json.dumps({"schema": "engineering_cycle.v1"}))
    rows = RemediationWorkflowAssembler(tmp_path).engineering_history()
    assert [row["status"] for row in rows] == ["no_changes_required", "passed"]
    assert all(row["base_sha"] == "a" * 40 for row in rows)

def test_external_engineering_evidence_directory_projects_no_changes(tmp_path):
    import json
    from application.admin.platform_control_center.remediation_workflow_assembler import RemediationWorkflowAssembler

    repo = tmp_path / "source"
    repo.mkdir()
    evidence = tmp_path / "reports"
    evidence.mkdir()
    (evidence / "repair_attempt.json").write_text(json.dumps({
        "schema": "engineering_attempt.v1", "status": "no_changes_required", "base_sha": "a" * 40,
    }))
    result = RemediationWorkflowAssembler(repo, evidence).engineering_evidence()
    assert result["status"] == "no_changes_required"
    assert result["applied_to_source"] is False
    assert result["current_head_verified"] is False
