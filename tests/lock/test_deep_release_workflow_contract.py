from __future__ import annotations

from pathlib import Path

from scripts.ci.config import project_shape_config

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/deep-release-validation.yml"


def test_deep_release_workflow_is_part_of_the_canonical_project_shape() -> None:
    config = project_shape_config(ROOT)

    assert WORKFLOW.relative_to(ROOT).as_posix() in config.allowed_workflows


def test_deep_release_workflow_is_exact_head_read_only_and_same_repo_only() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "contents: read" in text
    assert "persist-credentials: false" in text
    assert "Verify exact checkout" in text
    assert "git rev-parse HEAD" in text
    assert "github.event.pull_request.head.repo.full_name == github.repository" in text


def test_deep_release_workflow_uses_canonical_gates_and_real_probes() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "--gate postgres-migrations" in text
    assert "pg_dump" in text
    assert "run_staging_runtime_proof.sh" in text
    assert "timeout --signal=TERM --kill-after=30s 12m" in text
    assert "--gate staging-runtime" in text
    assert "--gate release" in text
    assert "python:3.12-slim@sha256:" in text
    assert "postgres:16@sha256:" in text
    assert 'echo "BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE=1" >> "$GITHUB_ENV"' not in text
    assert 'POSTGRES_RUNTIME_ENABLED: "1"' in text
    assert 'BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE: "1"' in text
    assert 'PGCONNECT_TIMEOUT: "10"' in text
    assert 'PGOPTIONS: "-c statement_timeout=60000 -c lock_timeout=10000"' in text
    assert "POSTGRES_EVENT_STORE_ENABLED" not in text
    assert "POSTGRES_BACKUP_EVIDENCE_OK=1" not in text


def test_deep_release_workflow_is_the_single_tag_release_owner() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "tags:" in text
    assert "- 'v*'" in text
    assert not (ROOT / ".github/workflows/release.yml").exists()
    assert not (ROOT / ".github/workflows/release-gates.yml").exists()


def test_deep_release_persists_full_evidence_only_outside_pull_requests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "if: always() && github.event_name != 'pull_request'" in text
    assert "name: deep-release-${{ env.BAIOS_CI_TARGET_SHA }}" in text


def test_ci_backup_encryption_roundtrip_precedes_restore_and_plain_dump_is_not_uploaded():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.index("encrypted_backup_roundtrip") < text.index("pg_restore --exit-on-error")
    assert "!artifacts/ci/postgres_backup.dump" in text
    assert '"encryption_scope": "ephemeral_ci_only"' in text
