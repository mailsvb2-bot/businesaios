from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from application.admin.platform_control_center.support import (
    RiskRecommendation,
    code_navigation_payload,
    patch_code_for,
    patch_shape_for,
    patch_template_for,
    stop_condition_text,
)
from scripts.ci.repository_sources import matches_verified_checkout, read_python_source, valid_engineering_evidence

CANON_PLATFORM_CONTROL_CENTER_REMEDIATION_WORKFLOW_ASSEMBLER = True


@dataclass(frozen=True)
class RemediationWorkflowAssembler:
    repo_root: Path
    evidence_root: Path | None = None

    def evidence_directory(self) -> Path:
        return self.evidence_root or self.repo_root / "artifacts/ci/ruff_debt_reduction"

    def evidence_boundary(self) -> Path:
        return self.evidence_root.resolve() if self.evidence_root is not None else self.repo_root.resolve()

    def engineering_evidence(self) -> dict[str, Any]:
        """Project bounded local operator evidence; never execute or expose a patch."""
        unavailable = {"status": "unavailable", "applied_to_source": False}
        directory = self.evidence_directory()
        try:
            if directory.is_symlink() or not directory.resolve().is_relative_to(self.evidence_boundary()):
                return unavailable
            def read(name: str, limit: int) -> bytes:
                path = directory / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError("invalid artifact")
                with path.open("rb") as stream:
                    data = stream.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("artifact too large")
                return data

            if not (directory / "verified_evidence.json").exists():
                attempt = json.loads(read("repair_attempt.json", 4096))
                base = attempt.get("base_sha", "")
                if (attempt.get("schema") == "engineering_attempt.v1"
                        and attempt.get("status") in {"running", "rejected", "no_changes_required"}
                        and isinstance(base, str) and re.fullmatch(r"[0-9a-f]{40,64}", base)):
                    return unavailable | {"status": "in_progress_or_interrupted" if attempt["status"] == "running" else attempt["status"], "base_sha": base,
                                          "reason": attempt.get("reason") if isinstance(attempt.get("reason"), str) and re.fullmatch(r"repair_[a-z_]+", attempt["reason"]) else None,
                                          "current_head_verified": False, "provenance": "local_operator_artifact"}
                return unavailable
            evidence = json.loads(read("verified_evidence.json", 65536))
            patch = read("verified.patch", 4 * 1024 * 1024)
            base = read("verified_base.txt", 128).decode().strip()
            if not isinstance(evidence, dict) or not valid_engineering_evidence(evidence, base=base, patch=patch):
                return unavailable
            head_matches = matches_verified_checkout(self.repo_root, base=base, patch=patch, candidate_status=evidence["status"])
            return {key: evidence[key] for key in (
                "status", "base_sha", "patch_sha256", "gate", "before", "after", "applied_to_source"
            )} | {key: evidence[key] for key in ("engineering_before", "engineering_after", "excluded_file_count") if key in evidence} | {"provenance": "local_operator_artifact", "current_head_verified": head_matches, "head_binding": "matched" if head_matches else "unverified_or_stale"}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return unavailable

    def architecture_evidence(self) -> dict[str, Any]:
        """Read only a bounded, revision-bound operator audit; never run it in HTTP."""
        unavailable = {"status": "unavailable"}
        path = self.evidence_directory() / "engineering_current.json"
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(self.evidence_boundary()):
                return unavailable
            with path.open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                return unavailable
            report = json.loads(raw)
            base = report["base_sha"]
            if report["schema"] != "engineering_audit.v1" or not re.fullmatch(r"[0-9a-f]{40,64}", base):
                return unavailable
            canon, integrity = report["canon"], report["integrity"]
            if type(canon["passed"]) is not bool or type(integrity["passed"]) is not bool:
                return unavailable
            matched = matches_verified_checkout(self.repo_root, base=base, patch=b"", candidate_status="verified_candidate")
            return {"status": ("passed" if canon["passed"] and integrity["passed"] else "findings") if matched else "stale",
                    "base_sha": base, "canon": canon, "integrity": integrity,
                    "current_head_verified": matched, "provenance": "local_operator_artifact"}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return unavailable

    def engineering_history(self) -> list[dict[str, Any]]:
        directory = self.evidence_directory() / "history"
        rows = []
        try:
            if directory.is_symlink() or not directory.resolve().is_relative_to(self.evidence_boundary()):
                return rows
            for path in sorted(directory.glob("*.json"), reverse=True)[:100]:
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    with path.open("rb") as stream:
                        raw = stream.read(4097)
                    if len(raw) > 4096:
                        continue
                    row = json.loads(raw)
                    if (row.get("schema") != "engineering_cycle.v1"
                            or not re.fullmatch(r"[0-9a-f]{40,64}", row["base_sha"])
                            or row["mode"] not in {"audit", "repair"}
                            or row["status"] not in {"passed", "findings", "rejected", "verified_candidate", "staged_candidate", "no_changes_required"}
                            or not re.fullmatch(r"[0-9T:+.Z-]{20,40}", row["finished_at"])):
                        continue
                    rows.append({key: row[key] for key in ("base_sha", "mode", "status", "finished_at")})
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    continue
        except OSError:
            return []
        return rows

    def file_meta(self, file_path: str) -> dict[str, Any]:
        target = self.repo_root / file_path
        try:
            text = read_python_source(target)
        except (OSError, ValueError):
            text = ''
        imports = 0
        if text:
            try:
                tree = ast.parse(text)
            except (ValueError, SyntaxError):
                tree = None
            if tree is not None:
                imports = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom))
        python_lines = sum(1 for line in text.splitlines() if line.strip())
        return {'python_lines': python_lines, 'imports': imports}

    @staticmethod
    def owner_guess_for_block(block: str, ownership_rows: Iterable[Mapping[str, Any]]) -> str:
        row = next((item for item in ownership_rows if str(item.get('block')) == block), None)
        if row is None:
            return 'unknown_owner'
        return str(row.get('owner_status') or 'unknown_owner')

    @staticmethod
    def file_architectural_score(*, file_meta: Mapping[str, Any], risks: Iterable[Mapping[str, Any]]) -> int:
        score = 100
        score -= min(25, int(file_meta.get('python_lines') or 0) // 40)
        score -= min(10, int(file_meta.get('imports') or 0))
        for risk in risks:
            score = min(score, int(risk.get('architectural_score') or score))
        return max(1, min(100, score))

    def build_file_passport(self, *, file_path: str, risk_rows: Iterable[Mapping[str, Any]], ownership_rows: Iterable[Mapping[str, Any]], dependency_rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        normalized = str(file_path).strip()
        block = normalized.split('/', 1)[0]
        matching_risks = [dict(item) for item in risk_rows if str(item.get('file_path')) == normalized or str(item.get('file_path')) == f'{block}/']
        file_meta = self.file_meta(normalized)
        related_dependencies = [dict(item) for item in dependency_rows if block in {str(item.get('source_block')), str(item.get('target_block'))}][:20]
        score = self.file_architectural_score(file_meta=file_meta, risks=matching_risks)
        owner = self.owner_guess_for_block(block, ownership_rows)
        return {
            'file_path': normalized,
            'block': block,
            'python_lines': file_meta['python_lines'],
            'imports': file_meta['imports'],
            'owner_guess': owner,
            'risk_rows': matching_risks,
            'architectural_score': score,
            'dependency_context': related_dependencies,
            'recommended_change': matching_risks[0]['recommended_change'] if matching_risks else 'No active risk row. Keep file owner-shaped and admin-visible.',
            'code_navigation': code_navigation_payload(normalized, matching_risks[0].get('line_hint') if matching_risks else 1),
            'passport_cards': {
                'structure': {'python_lines': file_meta['python_lines'], 'imports': file_meta['imports'], 'score': score},
                'ownership': {'block': block, 'owner_guess': owner},
                'risk_focus': matching_risks[:3],
            },
        }

    def build_remediation_workflow(self, *, file_path: str, risk_rows: Iterable[Mapping[str, Any]], risk_type: str = '') -> dict[str, Any]:
        normalized = str(file_path).strip()
        matching = next(
            (
                item for item in risk_rows
                if str(item.get('file_path')) == normalized and (not risk_type or str(item.get('risk_type')) == str(risk_type).strip())
            ),
            None,
        )
        risk = RiskRecommendation(
            file_path=normalized,
            severity=str((matching or {}).get('severity') or 'major'),
            risk_type=str((matching or {}).get('risk_type') or str(risk_type).strip() or 'manual_remediation'),
            summary=str((matching or {}).get('summary') or 'Manual remediation requested from platform admin.'),
            recommended_change=str((matching or {}).get('recommended_change') or 'Split semantics and keep one thin boundary surface.'),
            change_target=str((matching or {}).get('change_target') or 'owner-shaped module layout'),
            possible_conflict=(matching or {}).get('possible_conflict'),
            line_hint=(matching or {}).get('line_hint') or 1,
        )
        return {
            'file_path': normalized,
            'risk_type': risk.risk_type,
            'workflow_steps': [
                {'order': 1, 'title': 'Open file', 'detail': f'Inspect {normalized} at the hinted line and confirm mixed semantics.'},
                {'order': 2, 'title': 'Split ownership', 'detail': patch_shape_for(risk)},
                {'order': 3, 'title': 'Apply canonical patch', 'detail': patch_template_for(risk)},
                {'order': 4, 'title': 'Reflect in admin', 'detail': 'Update admin visibility and ensure the resulting feature remains observable in /web/platform-admin.'},
                {'order': 5, 'title': 'Verify stop condition', 'detail': stop_condition_text(risk.risk_type)},
            ],
            'patch_template': patch_template_for(risk),
            'patch_code': patch_code_for(risk),
            'code_navigation': code_navigation_payload(normalized, risk.line_hint),
            'next_action': 'manual_review_required',
        }

    def build_remediation_run(self, *, file_path: str, risk_rows: Iterable[Mapping[str, Any]], risk_type: str = '') -> dict[str, Any]:
        workflow = self.build_remediation_workflow(file_path=file_path, risk_rows=risk_rows, risk_type=risk_type)
        return {'status': 'prepared', **workflow}
