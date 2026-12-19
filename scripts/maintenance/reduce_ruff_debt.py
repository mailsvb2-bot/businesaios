from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def artifact_dir(root: Path) -> Path:
    configured = os.environ.get("BAIOS_ENGINEERING_EVIDENCE_DIR")
    path = Path(configured) if configured else root / "artifacts" / "ci" / "ruff_debt_reduction"
    if not path.is_absolute() or path.is_symlink():
        raise RuntimeError("repair_invalid_evidence_directory")
    path.mkdir(parents=True, exist_ok=True)
    return path


def quality_targets(root: Path) -> tuple[str, ...]:
    from scripts.ci.config import project_shape_config

    targets = project_shape_config(root).quality_targets
    if not targets:
        raise RuntimeError("quality_targets_missing")
    return tuple(str(root / target) for target in targets)


def run_command(argv: Sequence[str], *, cwd: Path) -> CommandResult:
    from scripts.ci.subprocess_io import run_command as ci_run_command

    result = ci_run_command(list(argv), cwd=cwd, echo_output=False)
    return CommandResult(tuple(argv), int(result.returncode), result.stdout, result.stderr)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            os.chmod(temporary, 0o640)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def load_ruff_json(result: CommandResult) -> list[dict[str, Any]]:
    raw = result.stdout.strip()
    if not raw and result.returncode == 0:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ruff_json_output_invalid: {result.returncode}: {result.stderr.strip()}") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, dict) for item in parsed):
        raise RuntimeError("ruff_json_output_not_list_of_findings")
    return parsed


def ruff_json_report(*, root: Path, targets: Sequence[str], output_path: Path) -> list[dict[str, Any]]:
    result = run_command([sys.executable, "-m", "ruff", "check", *targets, "--output-format", "json"], cwd=root)
    write_text(output_path, result.stdout)
    if result.stderr.strip():
        write_text(output_path.with_suffix(".stderr.txt"), result.stderr)
    if result.returncode not in {0, 1}:
        raise RuntimeError(f"ruff_json_report_failed\nreturncode={result.returncode}\nstderr={result.stderr.strip()}")
    return load_ruff_json(result)


PROFILES = {
    "canonical": ((), ()),
    "no-f401": ((".",), ("E", "I", "UP", "SIM", "B007", "B009", "B010", "B013", "B014", "B023", "B026", "B904")),
    "imports-compat": (("tools", "scripts", "tests"), ("I001",)),
    "simple-compat": (("tools", "scripts", "tests"), ("SIM101", "SIM102", "SIM103", "SIM118")),
    "typing-compat": (("tools", "scripts", "tests"), ("UP006", "UP007", "UP035", "UP037")),
    "typing-core-compat": (("application", "core", "interfaces", "services"), ("UP006", "UP007", "UP035", "UP037")),
}


def apply_safe_ruff_fixes(*, root: Path, targets: Sequence[str], artifact_root: Path, rules: Sequence[str] = ()) -> CommandResult:
    selection = ["--select", ",".join(rules)] if rules else []
    result = run_command([sys.executable, "-m", "ruff", "check", *targets, *selection, "--fix", "--no-unsafe-fixes", "--extend-ignore", "F401"], cwd=root)
    write_text(artifact_root / "safe_fix.stdout.txt", result.stdout)
    write_text(artifact_root / "safe_fix.stderr.txt", result.stderr)
    if result.returncode not in {0, 1}:
        raise RuntimeError(f"ruff_safe_fix_failed\nreturncode={result.returncode}\nstderr={result.stderr.strip()}")
    return result


def summarize(findings: Iterable[dict[str, Any]]) -> dict[str, Any]:
    items = list(findings)
    fixes = [item["fix"].get("applicability") for item in items if isinstance(item.get("fix"), dict)]
    return {
        "total": len(items),
        "fixable_safe": fixes.count("safe"),
        "fixable_unsafe_or_unknown": sum(bool(value) and value != "safe" for value in fixes),
        "by_code": dict(Counter(str(item.get("code") or "UNKNOWN") for item in items).most_common()),
        "top_files": dict(Counter(str(item.get("filename") or "UNKNOWN") for item in items).most_common(75)),
    }


def run_gate(*, root: Path, gate: str, strict_ruff: bool, artifact_root: Path) -> CommandResult:
    from scripts.ci.subprocess_io import run_command as ci_run_command

    argv = (sys.executable, "-m", "scripts.ci.cli", "--gate", gate)
    outcome = ci_run_command(argv, cwd=root, timeout=7200,
                             env={"PYTHONPATH": str(root), **({"BAIOS_REQUIRE_FULL_RUFF": "1"} if strict_ruff else {})},
                             echo_output=False)
    result = CommandResult(argv, outcome.returncode, outcome.stdout, outcome.stderr)
    write_text(artifact_root / f"gate_{gate}.stdout.txt", result.stdout)
    write_text(artifact_root / f"gate_{gate}.stderr.txt", result.stderr)
    return result


def collect_engineering_audit(root: Path, artifacts: Path, name: str) -> dict[str, Any]:
    """Invoke existing audit owners in the exact candidate checkout."""
    from scripts.ci.subprocess_io import run_command as ci_run_command

    code = (
        "import json; from dataclasses import asdict; from pathlib import Path; "
        "from tools.canon_audit.checks import run_canon_checks; "
        "from scripts.ci.step_integrity_auditor import _run_canonical_integrity_report; "
        "print(json.dumps({'canon': asdict(run_canon_checks(Path.cwd())), "
        "'integrity': asdict(_run_canonical_integrity_report())}))"
    )
    result = ci_run_command([sys.executable, "-c", code], cwd=root,
                            env={"PYTHONPATH": str(root)}, timeout=1800, echo_output=False)
    if result.returncode:
        raise RuntimeError("repair_engineering_audit_failed")
    report = json.loads(result.stdout)
    write_text(artifacts / f"engineering_{name}.json", json.dumps(report, ensure_ascii=False))
    return report


def audit_findings(report: dict[str, Any]) -> Counter:
    return Counter(
        [("canon", row["code"], row["subject"], row["message"]) for row in report["canon"]["violations"]]
        + [("integrity", row["check_id"], row["path"], row["severity"], row["message"])
           for row in report["integrity"]["findings"]]
    )


def audit_summary(report: dict[str, Any]) -> dict[str, Any]:
    return {"canon": {"passed": report["canon"]["passed"],
                      "score": report["canon"]["admission_score_100"],
                      "violations": len(report["canon"]["violations"])},
            "integrity": {"passed": report["integrity"]["ok"],
                          "summary": report["integrity"]["summary"],
                          "scorecard": report["integrity"]["scorecard"]}}


def diagnostic_counts(root: Path, findings: Iterable[dict[str, Any]]) -> Counter:
    """Identify diagnostics by repository-relative file and rule, not aggregate totals."""
    def key(item):
        path = (root / str(item["filename"])).resolve()
        if not path.is_relative_to(root.resolve()):
            raise RuntimeError("repair_diagnostic_outside_checkout")
        return path.relative_to(root.resolve()).as_posix(), str(item["code"])
    return Counter(map(key, findings))


def verify_diagnostic_reduction(root: Path, before_items, after_items) -> list[dict[str, Any]]:
    before = diagnostic_counts(root, before_items)
    after = diagnostic_counts(root, after_items)
    if after - before:
        raise RuntimeError("repair_new_diagnostics_rollback")
    removed = before - after
    if not removed:
        raise RuntimeError("repair_no_diagnostic_reduction")
    return [
        {"file": file, "rule": rule, "before": before[(file, rule)], "after": after[(file, rule)]}
        for file, rule in sorted(removed)
    ]


def isolate_conflicting_files(root: Path, before_items, after_items) -> list[str]:
    """Discard only files with increased diagnostics in the disposable worktree."""
    conflicts = sorted({file for file, _ in diagnostic_counts(root, after_items) - diagnostic_counts(root, before_items)})
    for file in conflicts:
        restored = run_command(["git", "--literal-pathspecs", "restore", "--source=HEAD", "--worktree", "--", file], cwd=root)
        if restored.returncode:
            raise RuntimeError("repair_conflict_restore_failed")
    return conflicts


def markdown_summary(*, before: dict[str, Any], after: dict[str, Any], gate: CommandResult | None) -> str:
    lines = [
        "# Ruff debt reduction report", "",
        f"Before total: {before['total']}",
        f"After total: {after['total']}",
        f"Reduced: {int(before['total']) - int(after['total'])}",
        f"Safe fixable before: {before['fixable_safe']}",
        f"Safe fixable after: {after['fixable_safe']}", "", "## Remaining by code",
        *(f"- {code}: {count}" for code, count in dict(after["by_code"]).items()),
        "", "## Remaining top files",
        *(f"- {count}: {filename}" for filename, count in dict(after["top_files"]).items()),
    ]
    if gate is not None:
        lines.extend(["", "## Gate", f"Command: `{' '.join(gate.argv)}`", f"Return code: {gate.returncode}"])
    return "\n".join([*lines, ""])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Controlled safe Ruff debt reduction runner.")
    parser.add_argument("--engineering-audit", action="store_true", help="Run full Canon and Integrity audits without repairing source.")
    parser.add_argument("--profile", choices=tuple(PROFILES), default="canonical")
    parser.add_argument("--apply-safe-fixes", action="store_true", help="Generate a verified patch in an isolated checkout; unsafe fixes are never enabled.")
    parser.add_argument("--stage-verified-fixes", action="store_true", help="Stage only the full-gate verified patch in the clean original checkout; never commit or deploy.")
    parser.add_argument("--gate", default="business-critical", help="CI gate to run after reporting/fixing.")
    parser.add_argument("--skip-gate", action="store_true", help="Do not run a CI gate after debt reporting/fixing.")
    parser.add_argument("--strict-gate-ruff", action="store_true", help="Document that the post-fix gate should be interpreted as strict-Ruff work.")
    parser.add_argument("--require-clean", action="store_true", help="Exit non-zero if any Ruff debt remains after fixes.")
    return parser


@contextmanager
def verified_fix_transaction(root: Path, enabled: bool):
    """Run candidate code in a disposable checkout, never mutate the source tree."""
    if not enabled:
        yield root
        return
    status = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
    if status.returncode or status.stdout.strip():
        raise RuntimeError("repair_requires_clean_checkout")
    with tempfile.TemporaryDirectory(prefix="bai-repair-") as directory:
        candidate = Path(directory) / "candidate"
        added = run_command(["git", "worktree", "add", "--detach", str(candidate), "HEAD"], cwd=root)
        if added.returncode:
            raise RuntimeError("repair_checkout_failed")
        try:
            yield candidate
        finally:
            removed = run_command(["git", "worktree", "remove", "--force", str(candidate)], cwd=root)
            if removed.returncode:
                raise RuntimeError("repair_cleanup_failed")


@contextmanager
def repair_lock(artifacts: Path):
    # Fail closed on platforms without the operator lock implementation.
    import fcntl

    fd = os.open(artifacts / "repair.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("repair_already_running") from exc
        yield


def record_cycle(artifacts: Path, *, mode: str, base_sha: str, status: str) -> None:
    """Persist bounded, immutable-per-run outcome metadata, without raw logs or patches."""
    from uuid import uuid4

    now = datetime.now(UTC)
    history = artifacts / "history"
    history.mkdir(exist_ok=True)
    name = f"{now.strftime('%Y%m%dT%H%M%S%f')}-{uuid4().hex}.json"
    write_text(history / name, json.dumps({
        "schema": "engineering_cycle.v1", "base_sha": base_sha,
        "mode": mode, "status": status, "finished_at": now.isoformat(),
    }, sort_keys=True))
    for old in sorted(history.glob("*.json"), reverse=True)[100:]:
        old.unlink()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = repo_root()
    if args.engineering_audit and args.apply_safe_fixes:
        raise SystemExit("use repair mode for automatic before/after audits")
    if args.apply_safe_fixes and (args.skip_gate or args.gate != "full"):
        raise SystemExit("automatic fixes require --gate full")
    if args.stage_verified_fixes and not args.apply_safe_fixes:
        raise SystemExit("--stage-verified-fixes requires --apply-safe-fixes")
    artifacts = artifact_dir(root)
    with repair_lock(artifacts):
        if args.engineering_audit:
            (artifacts / "engineering_current.json").unlink(missing_ok=True)
            with verified_fix_transaction(root, True) as candidate:
                base = run_command(["git", "rev-parse", "HEAD"], cwd=candidate)
                report = collect_engineering_audit(candidate, artifacts, "baseline")
                status = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=candidate)
                if base.returncode or status.returncode or status.stdout.strip():
                    raise RuntimeError("repair_audit_checkout_changed")
            write_text(artifacts / "engineering_current.json", json.dumps({
                "schema": "engineering_audit.v1", "base_sha": base.stdout.strip(),
                **audit_summary(report),
            }))
            passed = report["canon"]["passed"] and report["integrity"]["ok"]
            record_cycle(artifacts, mode="audit", base_sha=base.stdout.strip(),
                         status="passed" if passed else "findings")
            return 0 if passed else 1
        return run_attempt(args, root, artifacts)


def run_attempt(args, root: Path, artifacts: Path) -> int:
    if args.apply_safe_fixes:
        for name in ("summary.json", "summary.md", "verified.patch", "verified_base.txt", "verified_evidence.json", "repair_attempt.json", "excluded_files.json"):
            (artifacts / name).unlink(missing_ok=True)
        base = run_command(["git", "rev-parse", "HEAD"], cwd=root)
        if base.returncode:
            raise RuntimeError("repair_head_unavailable")
        attempt = {"schema": "engineering_attempt.v1", "base_sha": base.stdout.strip(), "status": "running"}
        write_text(artifacts / "repair_attempt.json", json.dumps(attempt))
    try:
        with verified_fix_transaction(root, args.apply_safe_fixes) as candidate:
            result = _run_reduction(args, candidate, artifacts)
        verified = (artifacts / "verified_evidence.json").is_file()
        if result == 0 and args.stage_verified_fixes and verified:
            stage_verified_patch(root, artifacts)
    except BaseException as exc:
        if args.apply_safe_fixes:
            reason = str(exc)
            attempt.update(status="rejected", reason=reason if re.fullmatch(r"repair_[a-z_]+", reason) else "repair_execution_failed")
            for name in ("verified.patch", "verified_base.txt", "verified_evidence.json"):
                (artifacts / name).unlink(missing_ok=True)
            write_text(artifacts / "repair_attempt.json", json.dumps(attempt))
            record_cycle(artifacts, mode="repair", base_sha=attempt["base_sha"], status="rejected")
        raise
    if args.apply_safe_fixes:
        status = "rejected" if result else ("staged_candidate" if args.stage_verified_fixes else "verified_candidate") if verified else "no_changes_required"
        attempt.update(status=status)
        write_text(artifacts / "repair_attempt.json", json.dumps(attempt))
        record_cycle(artifacts, mode="repair", base_sha=attempt["base_sha"], status=status)
    return result


def stage_verified_patch(root: Path, artifacts: Path) -> None:
    """Stage an exact verified candidate; never commit, push or deploy."""
    from scripts.ci.repository_sources import valid_engineering_evidence

    evidence_path = artifacts / "verified_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    patch_path = artifacts / "verified.patch"
    patch = patch_path.read_bytes()
    base = run_command(["git", "rev-parse", "HEAD"], cwd=root)
    status = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
    if (
        not isinstance(evidence, dict) or evidence.get("status") != "verified_candidate"
        or base.returncode or status.returncode or status.stdout.strip()
        or not valid_engineering_evidence(evidence, base=base.stdout.strip(), patch=patch)
    ):
        raise RuntimeError("repair_stage_precondition_failed")
    with tempfile.TemporaryDirectory(prefix="bai-verified-patch-") as directory:
        sealed = Path(directory) / "candidate.patch"
        sealed.write_bytes(patch)
        # One atomic index/worktree apply, from the exact digest-checked bytes.
        if run_command(["git", "apply", "--index", str(sealed)], cwd=root).returncode:
            raise RuntimeError("repair_stage_failed")
    staged = run_command(["git", "diff", "--cached", "--binary", "HEAD", "--"], cwd=root)
    if staged.returncode or staged.stdout.encode("utf-8") != patch:
        raise RuntimeError("repair_staged_diff_mismatch")
    evidence.update(status="staged_candidate", applied_to_source=True)
    write_text(evidence_path, json.dumps(evidence, sort_keys=True) + "\n")


def _run_reduction(args, root: Path, artifacts: Path) -> int:
    scopes, rules = PROFILES[args.profile]
    fix_targets = tuple(str(root / scope) for scope in scopes if (root / scope).exists()) if scopes else quality_targets(root)
    targets = tuple(dict.fromkeys((*quality_targets(root), *fix_targets)))
    if not fix_targets:
        raise RuntimeError("repair_profile_scope_missing")

    if args.apply_safe_fixes:
        for name in ("verified.patch", "verified_base.txt", "verified_evidence.json"):
            (artifacts / name).unlink(missing_ok=True)
    before_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_before.json")
    before = summarize(before_items)
    baseline_audit = collect_engineering_audit(root, artifacts, "before") if args.apply_safe_fixes else None

    if args.apply_safe_fixes:
        apply_safe_ruff_fixes(root=root, targets=fix_targets, artifact_root=artifacts, rules=rules)

    after_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_after.json")
    excluded_files = []
    if args.apply_safe_fixes:
        excluded_files = isolate_conflicting_files(root, before_items, after_items)
        if excluded_files:
            write_text(artifacts / "excluded_files.json", json.dumps(excluded_files))
            after_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_after.json")
    after = summarize(after_items)

    candidate_patch = None
    resolved_diagnostics = []
    if args.apply_safe_fixes and not before_items and not after_items:
        clean = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
        if clean.returncode or clean.stdout.strip():
            raise RuntimeError("repair_unexpected_diff")
        if not baseline_audit["canon"]["passed"] or not baseline_audit["integrity"]["ok"]:
            raise RuntimeError("repair_non_ruff_findings_require_review")
        gate = run_gate(root=root, gate="full", strict_ruff=bool(args.strict_gate_ruff), artifact_root=artifacts)
        if gate.returncode:
            raise RuntimeError("repair_verification_failed_rollback")
        final = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_verified.json")
        clean = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
        if final or clean.returncode or clean.stdout.strip():
            raise RuntimeError("repair_post_gate_diagnostics_changed")
        write_text(artifacts / "summary.json", json.dumps({
            "status": "no_changes_required", "before": before, "after": after,
            "gate": {"returncode": gate.returncode}, "unsafe_fixes_applied": False,
        }))
        return 0
    if args.apply_safe_fixes:
        resolved_diagnostics = verify_diagnostic_reduction(root, before_items, after_items)
        candidate_patch = run_command(["git", "diff", "--binary", "HEAD", "--"], cwd=root)
        if candidate_patch.returncode or not candidate_patch.stdout.strip():
            raise RuntimeError("repair_diff_missing")
        candidate_audit = collect_engineering_audit(root, artifacts, "candidate")
        if audit_findings(candidate_audit) - audit_findings(baseline_audit):
            raise RuntimeError("repair_new_architecture_findings")
    gate_result = None
    if not args.skip_gate:
        gate_result = run_gate(root=root, gate=str(args.gate), strict_ruff=bool(args.strict_gate_ruff), artifact_root=artifacts)

    summary = {
        "artifact": "ruff_debt_reduction",
        "safe_fixes_applied": bool(args.apply_safe_fixes),
        "excluded_files": excluded_files,
        "profile": args.profile,
        "unsafe_fixes_applied": False,
        "before": before,
        "after": after,
        "reduced_total": int(before["total"]) - int(after["total"]),
        "gate": None if gate_result is None else {"argv": list(gate_result.argv), "returncode": gate_result.returncode},
    }
    write_text(artifacts / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    write_text(artifacts / "summary.md", markdown_summary(before=before, after=after, gate=gate_result))

    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))

    if args.apply_safe_fixes and (
        gate_result is None or gate_result.returncode != 0
        or after["total"] >= before["total"]
        or (args.require_clean and after["total"] != 0)
    ):
        raise RuntimeError("repair_verification_failed_rollback")
    if args.apply_safe_fixes:
        final_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_verified.json")
        if diagnostic_counts(root, final_items) != diagnostic_counts(root, after_items):
            raise RuntimeError("repair_post_gate_diagnostics_changed")
        patch = run_command(["git", "diff", "--binary", "HEAD", "--"], cwd=root)
        if patch.returncode or not patch.stdout.strip() or patch.stdout != candidate_patch.stdout:
            raise RuntimeError("repair_diff_missing")
        base = run_command(["git", "rev-parse", "HEAD"], cwd=root)
        if base.returncode:
            raise RuntimeError("repair_head_unavailable")
        write_text(artifacts / "verified_base.txt", base.stdout.strip() + "\n")
        write_text(artifacts / "verified.patch", patch.stdout)
        write_text(artifacts / "verified_evidence.json", json.dumps({
            "schema": "engineering_repair.v1", "base_sha": base.stdout.strip(),
            "patch_sha256": sha256(patch.stdout.encode("utf-8")).hexdigest(),
            "gate": "full", "gate_returncode": gate_result.returncode,
            "before": before["total"], "after": after["total"],
            "resolved_diagnostics": resolved_diagnostics,
            "excluded_file_count": len(excluded_files),
            "engineering_before": audit_summary(baseline_audit),
            "engineering_after": audit_summary(candidate_audit),
            "status": "verified_candidate", "applied_to_source": False,
        }, sort_keys=True) + "\n")
    if args.require_clean and int(after["total"]) != 0:
        return 2
    if gate_result is not None and gate_result.returncode != 0:
        return gate_result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
