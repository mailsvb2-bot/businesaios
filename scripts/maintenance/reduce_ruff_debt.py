from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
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
    path = root / "artifacts" / "ci" / "ruff_debt_reduction"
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
    path.write_text(text, encoding="utf-8")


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
    result = run_command(
        [sys.executable, "-m", "ruff", "check", *targets, "--output-format", "json"],
        cwd=root,
    )
    write_text(output_path, result.stdout)
    if result.stderr.strip():
        write_text(output_path.with_suffix(".stderr.txt"), result.stderr)
    if result.returncode not in {0, 1}:
        raise RuntimeError(
            "ruff_json_report_failed\n"
            f"returncode={result.returncode}\n"
            f"stderr={result.stderr.strip()}"
        )
    return load_ruff_json(result)


def apply_safe_ruff_fixes(*, root: Path, targets: Sequence[str], artifact_root: Path) -> CommandResult:
    result = run_command([sys.executable, "-m", "ruff", "check", *targets, "--fix", "--no-unsafe-fixes", "--extend-ignore", "F401"], cwd=root)
    write_text(artifact_root / "safe_fix.stdout.txt", result.stdout)
    write_text(artifact_root / "safe_fix.stderr.txt", result.stderr)
    if result.returncode not in {0, 1}:
        raise RuntimeError(
            "ruff_safe_fix_failed\n"
            f"returncode={result.returncode}\n"
            f"stderr={result.stderr.strip()}"
        )
    return result


def summarize(findings: Iterable[dict[str, Any]]) -> dict[str, Any]:
    items = list(findings)
    by_code = Counter(str(item.get("code") or "UNKNOWN") for item in items)
    by_file = Counter(str(item.get("filename") or "UNKNOWN") for item in items)
    fixable = 0
    unsafe_fixable = 0
    for item in items:
        fix = item.get("fix")
        if not isinstance(fix, dict):
            continue
        applicability = str(fix.get("applicability") or "")
        if applicability == "safe":
            fixable += 1
        elif applicability:
            unsafe_fixable += 1
    return {
        "total": len(items),
        "fixable_safe": fixable,
        "fixable_unsafe_or_unknown": unsafe_fixable,
        "by_code": dict(by_code.most_common()),
        "top_files": dict(by_file.most_common(75)),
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


def diagnostic_counts(root: Path, findings: Iterable[dict[str, Any]]) -> Counter:
    """Identify diagnostics by repository-relative file and rule, not aggregate totals."""
    counts: Counter = Counter()
    for item in findings:
        filename = Path(str(item["filename"]))
        path = (root / filename).resolve()
        if not path.is_relative_to(root.resolve()):
            raise RuntimeError("repair_diagnostic_outside_checkout")
        counts[(path.relative_to(root.resolve()).as_posix(), str(item["code"]))] += 1
    return counts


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


def markdown_summary(*, before: dict[str, Any], after: dict[str, Any], gate: CommandResult | None) -> str:
    lines = [
        "# Ruff debt reduction report",
        "",
        f"Before total: {before['total']}",
        f"After total: {after['total']}",
        f"Reduced: {int(before['total']) - int(after['total'])}",
        f"Safe fixable before: {before['fixable_safe']}",
        f"Safe fixable after: {after['fixable_safe']}",
        "",
        "## Remaining by code",
    ]
    for code, count in dict(after["by_code"]).items():
        lines.append(f"- {code}: {count}")
    lines.extend(["", "## Remaining top files"])
    for filename, count in dict(after["top_files"]).items():
        lines.append(f"- {count}: {filename}")
    if gate is not None:
        lines.extend(
            [
                "",
                "## Gate",
                f"Command: `{' '.join(gate.argv)}`",
                f"Return code: {gate.returncode}",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Controlled safe Ruff debt reduction runner.")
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


def main() -> int:
    args = build_parser().parse_args()
    root = repo_root()
    if args.apply_safe_fixes and (args.skip_gate or args.gate != "full"):
        raise SystemExit("automatic fixes require --gate full")
    if args.stage_verified_fixes and not args.apply_safe_fixes:
        raise SystemExit("--stage-verified-fixes requires --apply-safe-fixes")
    artifacts = artifact_dir(root)
    with verified_fix_transaction(root, args.apply_safe_fixes) as candidate:
        result = _run_reduction(args, candidate, artifacts)
    if result == 0 and args.stage_verified_fixes:
        stage_verified_patch(root, artifacts)
    return result


def stage_verified_patch(root: Path, artifacts: Path) -> None:
    """Stage an exact verified candidate; never commit, push or deploy."""
    evidence_path = artifacts / "verified_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    patch_path = artifacts / "verified.patch"
    patch = patch_path.read_bytes()
    base = run_command(["git", "rev-parse", "HEAD"], cwd=root)
    status = run_command(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root)
    if (
        evidence.get("schema") != "engineering_repair.v1"
        or evidence.get("status") != "verified_candidate"
        or evidence.get("gate") != "full"
        or evidence.get("gate_returncode") != 0
        or evidence.get("applied_to_source") is not False
        or base.returncode or base.stdout.strip() != evidence.get("base_sha")
        or status.returncode or status.stdout.strip()
        or sha256(patch).hexdigest() != evidence.get("patch_sha256")
    ):
        raise RuntimeError("repair_stage_precondition_failed")
    check = run_command(["git", "apply", "--index", "--check", str(patch_path)], cwd=root)
    if check.returncode:
        raise RuntimeError("repair_stage_check_failed")
    # git apply is atomic by default (no --reject), and --index verifies
    # the affected worktree files against the index before changing them.
    applied = run_command(["git", "apply", "--index", str(patch_path)], cwd=root)
    if applied.returncode:
        raise RuntimeError("repair_stage_failed")
    evidence.update(status="staged_candidate", applied_to_source=True)
    write_text(evidence_path, json.dumps(evidence, sort_keys=True) + "\n")


def _run_reduction(args, root: Path, artifacts: Path) -> int:
    targets = quality_targets(root)

    if args.apply_safe_fixes:
        (artifacts / "verified.patch").unlink(missing_ok=True)
        (artifacts / "verified_base.txt").unlink(missing_ok=True)
        (artifacts / "verified_evidence.json").unlink(missing_ok=True)
    before_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_before.json")
    before = summarize(before_items)

    if args.apply_safe_fixes:
        apply_safe_ruff_fixes(root=root, targets=targets, artifact_root=artifacts)

    after_items = ruff_json_report(root=root, targets=targets, output_path=artifacts / "ruff_after.json")
    after = summarize(after_items)

    candidate_patch = None
    resolved_diagnostics = []
    if args.apply_safe_fixes:
        resolved_diagnostics = verify_diagnostic_reduction(root, before_items, after_items)
        candidate_patch = run_command(["git", "diff", "--binary", "HEAD", "--"], cwd=root)
        if candidate_patch.returncode or not candidate_patch.stdout.strip():
            raise RuntimeError("repair_diff_missing")
    gate_result = None
    if not args.skip_gate:
        gate_result = run_gate(root=root, gate=str(args.gate), strict_ruff=bool(args.strict_gate_ruff), artifact_root=artifacts)

    summary = {
        "artifact": "ruff_debt_reduction",
        "safe_fixes_applied": bool(args.apply_safe_fixes),
        "unsafe_fixes_applied": False,
        "before": before,
        "after": after,
        "reduced_total": int(before["total"]) - int(after["total"]),
        "gate": None
        if gate_result is None
        else {
            "argv": list(gate_result.argv),
            "returncode": gate_result.returncode,
        },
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
            "status": "verified_candidate", "applied_to_source": False,
        }, sort_keys=True) + "\n")
    if args.require_clean and int(after["total"]) != 0:
        return 2
    if gate_result is not None and gate_result.returncode != 0:
        return gate_result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
