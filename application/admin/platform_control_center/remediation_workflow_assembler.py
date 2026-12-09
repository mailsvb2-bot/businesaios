from __future__ import annotations

import ast
import json
import re
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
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

CANON_PLATFORM_CONTROL_CENTER_REMEDIATION_WORKFLOW_ASSEMBLER = True


@dataclass(frozen=True)
class RemediationWorkflowAssembler:
    repo_root: Path

    def engineering_evidence(self) -> dict[str, Any]:
        """Project bounded local operator evidence; never execute or expose a patch."""
        unavailable = {"status": "unavailable", "applied_to_source": False}
        directory = self.repo_root / "artifacts/ci/ruff_debt_reduction"
        try:
            if not directory.resolve().is_relative_to(self.repo_root.resolve()):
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

            evidence = json.loads(read("verified_evidence.json", 16384))
            patch = read("verified.patch", 4 * 1024 * 1024)
            base = read("verified_base.txt", 128).decode().strip()
            if (
                evidence.get("schema") != "engineering_repair.v1"
                or evidence.get("status") not in {"verified_candidate", "staged_candidate"}
                or evidence.get("gate") != "full"
                or type(evidence.get("gate_returncode")) is not int
                or evidence["gate_returncode"] != 0
                or evidence.get("applied_to_source") is not (evidence["status"] == "staged_candidate")
                or not re.fullmatch(r"[0-9a-f]{40,64}", base)
                or base != evidence.get("base_sha")
                or not patch.startswith(b"diff --git ")
                or sha256(patch).hexdigest() != evidence.get("patch_sha256")
                or type(evidence.get("before")) is not int
                or type(evidence.get("after")) is not int
                or not 0 <= evidence["after"] < evidence["before"]
            ):
                return unavailable
            head_matches = self._matches_current_checkout(base, patch, evidence["status"])
            return {key: evidence[key] for key in (
                "status", "base_sha", "patch_sha256", "gate", "before", "after", "applied_to_source"
            )} | {"provenance": "local_operator_artifact", "current_head_verified": head_matches, "head_binding": "matched" if head_matches else "unverified_or_stale"}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return unavailable

    def _matches_current_checkout(self, base: str, patch: bytes, candidate_status: str) -> bool:
        """A verified candidate is not proof that the deployed revision passed CI."""
        def git(*args: str):
            return subprocess.run(
                ["git", "-C", str(self.repo_root), *args],
                capture_output=True, timeout=5, check=False,
            )
        try:
            head = git("rev-parse", "HEAD")
            status = git("status", "--porcelain", "--untracked-files=all")
            if head.returncode or status.returncode or head.stdout.strip().decode("ascii") != base:
                return False
            if candidate_status == "verified_candidate":
                return not status.stdout.strip()
            staged = git("diff", "--cached", "--binary", "HEAD", "--")
            unstaged = git("diff", "--binary", "--")
            return (staged.returncode == unstaged.returncode == 0 and staged.stdout == patch
                    and not unstaged.stdout and not any(line.startswith(b"??") for line in status.stdout.splitlines()))
        except (OSError, UnicodeError, subprocess.SubprocessError):
            return False

    def file_meta(self, file_path: str) -> dict[str, Any]:
        target = self.repo_root / file_path
        try:
            text = target.read_text(encoding='utf-8')
        except Exception:
            text = ''
        imports = 0
        if text:
            try:
                tree = ast.parse(text)
            except Exception:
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
        return {
            'file_path': normalized,
            'block': block,
            'python_lines': file_meta['python_lines'],
            'imports': file_meta['imports'],
            'owner_guess': self.owner_guess_for_block(block, ownership_rows),
            'risk_rows': matching_risks,
            'architectural_score': score,
            'dependency_context': related_dependencies,
            'recommended_change': matching_risks[0]['recommended_change'] if matching_risks else 'No active risk row. Keep file owner-shaped and admin-visible.',
            'code_navigation': code_navigation_payload(normalized, matching_risks[0].get('line_hint') if matching_risks else 1),
            'passport_cards': {
                'structure': {'python_lines': file_meta['python_lines'], 'imports': file_meta['imports'], 'score': score},
                'ownership': {'block': block, 'owner_guess': self.owner_guess_for_block(block, ownership_rows)},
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
            'next_action': 'apply_patch_then_refresh_admin',
        }

    def build_remediation_run(self, *, file_path: str, risk_rows: Iterable[Mapping[str, Any]], risk_type: str = '') -> dict[str, Any]:
        workflow = self.build_remediation_workflow(file_path=file_path, risk_rows=risk_rows, risk_type=risk_type)
        return {'status': 'prepared', **workflow}
