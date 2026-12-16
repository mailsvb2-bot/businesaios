from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from application.admin.platform_control_center import (
    OwnershipViewBuilder,
    PatchSuggestionEngine,
    RemediationWorkflowAssembler,
    RiskProjectionLayer,
    SnapshotDiffService,
)
from runtime.business_autonomy.platform_admin_layout_store import FilePlatformAdminLayoutStore
from runtime.business_autonomy.platform_admin_snapshot_store import FilePlatformAdminSnapshotStore
from runtime.inference.providers.provider_health_monitor import observed_llm_health

CANON_PLATFORM_CONTROL_CENTER_SERVICE = True
PLATFORM_ADMIN_RUNTIME_MODE = "read_only_advisory"


@dataclass(frozen=True)
class PlatformControlCenterService:
    repo_root: Path
    layout_store: FilePlatformAdminLayoutStore | None = None
    snapshot_store: FilePlatformAdminSnapshotStore | None = None
    engineering_evidence_root: Path | None = None
    llm_event_store: Any = None

    @classmethod
    def for_repo(cls, repo_root: str | Path | None = None) -> PlatformControlCenterService:
        configured = os.environ.get('BAIOS_ENGINEERING_EVIDENCE_DIR') if repo_root is None else None
        return cls(repo_root=Path(repo_root or '.').resolve(),
                   engineering_evidence_root=Path(configured) if configured and Path(configured).is_absolute() else None)

    def _scan(self):
        projection = RiskProjectionLayer(self.repo_root)
        blocks, files = projection.build_block_rows()
        risks = projection.build_risk_recommendations(block_rows=blocks, python_files=files)
        dependencies = projection.build_dependency_rows(python_files=files)
        owners = OwnershipViewBuilder().build_ownership_rows(block_rows=blocks, dependency_rows=dependencies, risks=risks)
        conflicts = projection.build_conflict_rows(block_rows=blocks, dependency_rows=dependencies)
        return blocks, risks, dependencies, owners, conflicts

    def _risk_rows(self, risks):
        return [risk.as_dict() for risk in risks]

    @staticmethod
    def _severity_counts(risks):
        return {level: sum(r.severity == level for r in risks) for level in ('critical', 'major', 'minor')}

    def build_overview(self, *, tenant_id: str, business_id: str) -> dict[str, Any]:
        from runtime.platform import diagnostics

        blocks, risks, dependencies, owners, conflicts = self._scan()
        native = diagnostics()
        risk_rows = self._risk_rows(risks)
        stop_conditions = self.build_stop_conditions()
        assembler = RemediationWorkflowAssembler(self.repo_root, self.engineering_evidence_root)
        engineering = assembler.engineering_evidence()
        architecture = assembler.architecture_evidence()
        history = assembler.engineering_history()
        return {
            'tenant_id': tenant_id,
            'business_id': business_id,
            'llm_health': observed_llm_health(event_store=self.llm_event_store, tenant_id=tenant_id),
            'engineering_evidence': engineering,
            'architecture_evidence': architecture,
            'engineering_history': history,
            'snapshot_capture_available': self.snapshot_store is not None,
            'runtime_mode': PLATFORM_ADMIN_RUNTIME_MODE,
            'summary_cards': [
                {'title': 'Architecture findings', 'value': len(risks), 'status': 'warning'},
                {'title': 'Admin surface', 'value': 'advisory', 'status': 'warning'},
                {'title': 'Engineering repair', 'value': engineering['status'], 'status': 'warning'},
                {'title': 'Engineering cycles', 'value': len(history), 'status': 'ok' if history else 'warning'},
                {'title': 'Full architecture audit', 'value': architecture['status'], 'status': 'warning'},
                {'title': 'UIII native analytics', 'value': native['status'],
                 'status': 'ok' if native['status'] == 'native_verified' else 'warning'},
            ],
            'block_rows': blocks,
            'graphs': {'dependency_nodes': len(blocks), 'ownership_nodes': len(owners), 'source': 'representative_scan'},
            'risk_rows': risk_rows,
            'native_analytics': native,
            'canon_status': {
                'admin_surface_required_for_new_features': True,
                'production_ready': False,
                'reason': 'control-plane overview is a read-only advisory surface until backed by full repository/runtime scan and green gates',
            },
            'dependency_rows': dependencies,
            'remediation_rows': PatchSuggestionEngine().build_remediation_rows(risks),
            'risk_diff': self._risk_diff(tenant_id, blocks=blocks, risks=risks),
            'ownership_rows': owners,
            'patch_suggestions': self._patch_rows(risks),
            'stop_conditions': stop_conditions['rows'],
            'admin_contract': {
                'recommended_admin_artifacts': ['dashboard', 'risk_registry', 'remediation_workflow'],
                'status': PLATFORM_ADMIN_RUNTIME_MODE,
            },
            'live_widget_bundle': self.build_live_widget_bundle(overview_payload={}),
            'visual_conflict_map': RiskProjectionLayer(self.repo_root).build_visual_conflict_map(conflict_rows=conflicts),
        }

    def build_risk_registry(self) -> dict[str, Any]:
        risks = self._scan()[1]
        rows = self._risk_rows(risks)
        return {'count': len(rows), 'severity_counts': self._severity_counts(risks), 'risk_rows': rows}

    def build_dependency_graph(self) -> dict[str, Any]:
        rows = RiskProjectionLayer(self.repo_root).build_dependency_rows()
        return {'rows': rows, 'dependency_rows': rows, 'graph_source': 'representative_scan'}

    def build_remediation_plan(self) -> dict[str, Any]:
        rows = PatchSuggestionEngine().build_remediation_rows(self._scan()[1])
        return {'rows': rows, 'remediation_rows': rows, 'mode': PLATFORM_ADMIN_RUNTIME_MODE}

    def build_risk_diff(self, *, tenant_id: str) -> dict[str, Any]:
        return self._risk_diff(tenant_id)

    def _risk_diff(self, tenant_id: str, *, blocks=None, risks=None) -> dict[str, Any]:
        previous = self.snapshot_store.read_snapshot(snapshot_name=f'{tenant_id}:latest') if self.snapshot_store else None
        if previous is not None:
            current = self._snapshot_payload(blocks=blocks, risks=risks)
            diff = SnapshotDiffService().build_risk_diff(previous_snapshot=previous, current_snapshot=current)
            return {**diff, 'tenant_id': tenant_id, 'added': len(diff['new_risks']), 'removed': len(diff['resolved_risks']), 'changed': len(diff['changed_severity']), 'risk_diff_rows': diff['new_risks'] + diff['resolved_risks'] + diff['changed_severity'], 'summary': 'representative risk scan comparison'}
        rows = [{'risk_type': 'snapshot_diff_unavailable', 'change': 'unknown', 'reason': 'no persisted baseline snapshot wired into this service'}]
        return {'tenant_id': tenant_id, 'added': 0, 'removed': 0, 'changed': 0, 'snapshot_available': False, 'risk_diff_rows': rows, 'summary': 'snapshot diff is unavailable, not clean'}

    def build_ownership_graph(self) -> dict[str, Any]:
        rows = self._scan()[3]
        return {'rows': rows, 'ownership_rows': rows}

    def _patch_rows(self, risks):
        return PatchSuggestionEngine().build_patch_suggestions(risks)

    def build_patch_suggestions(self) -> dict[str, Any]:
        rows = self._patch_rows(self._scan()[1])
        return {'rows': rows, 'patch_suggestion_rows': rows, 'patch_suggestions': rows}

    def build_snapshot_diff_view(self, *, tenant_id: str) -> dict[str, Any]:
        rows = [{'file_path': 'repository', 'status': 'unknown', 'reason': 'baseline snapshot store is not wired'}]
        return {'tenant_id': tenant_id, 'changed_files': None, 'summary': 'snapshot drift cannot be determined from this advisory service', 'snapshot_available': False, 'code_diff_rows': rows}

    def build_file_passport(self, *, file_path: str) -> dict[str, Any]:
        path = (self.repo_root / file_path).resolve()
        if not path.is_relative_to(self.repo_root) or path.suffix != '.py' or not path.is_file():
            raise ValueError('repository Python source required')
        _, risks, dependencies, owners, _ = self._scan()
        return RemediationWorkflowAssembler(self.repo_root).build_file_passport(
            file_path=path.relative_to(self.repo_root).as_posix(), risk_rows=self._risk_rows(risks), ownership_rows=owners, dependency_rows=dependencies)

    def build_ownership_drilldown(self, *, block: str) -> dict[str, Any]:
        rows = [row for row in self._scan()[3] if row['block'] == block]
        return {'block': block, 'owners': rows, 'owner_rows': rows}

    def build_risk_trends(self, *, tenant_id: str) -> dict[str, Any]:
        if self.snapshot_store is not None:
            history = SnapshotDiffService().build_trend_rows(snapshot_store=self.snapshot_store, tenant_id=tenant_id)
            if history:
                return {'tenant_id': tenant_id, 'trend_rows': history, 'trend_available': True, 'source': 'representative_scan'}
        rows = [{'period': 'current', **self.build_risk_registry()['severity_counts'], 'source': 'representative_scan'}]
        return {'tenant_id': tenant_id, 'trend_rows': rows, 'trend_available': False, 'reason': 'historical risk snapshots are not wired'}

    def build_maturity_trends(self, *, tenant_id: str) -> dict[str, Any]:
        if self.snapshot_store is not None:
            history = SnapshotDiffService().build_block_maturity_trend_rows(snapshot_store=self.snapshot_store, tenant_id=tenant_id)
            if history:
                return {'tenant_id': tenant_id, 'trend_rows': history, 'maturity_trend_rows': history, 'trend_available': True, 'source': 'structural_heuristic_not_release_readiness'}
        rows = [{'period': 'current', 'maturity': None, 'source': 'not_computed'}]
        return {'tenant_id': tenant_id, 'trend_rows': rows, 'maturity_trend_rows': rows, 'trend_available': False, 'reason': 'maturity is not computed without repository gates and runtime evidence'}

    def _snapshot_payload(self, *, blocks=None, risks=None) -> dict[str, Any]:
        if blocks is None or risks is None:
            blocks, risks, _, _, _ = self._scan()
        counts = self._severity_counts(risks)
        return {'captured_at_utc': datetime.now(UTC).isoformat(), 'block_rows': blocks,
                'risk_rows': self._risk_rows(risks), 'severity_counts': counts,
                'trend_metrics': {'total_risks': len(risks), **{f'{k}_risks': v for k, v in counts.items()}}}

    def capture_snapshot(self, *, tenant_id: str) -> dict[str, Any]:
        if self.snapshot_store is None or not tenant_id.strip():
            raise ValueError('snapshot store and tenant required')
        return self.snapshot_store.write_snapshot(snapshot_name=f'{tenant_id}:latest', payload=self._snapshot_payload())

    def build_stop_conditions(self) -> dict[str, Any]:
        rows = [
            {'name': 'full_pytest_green', 'state': 'open', 'required_for': 'production_ready'},
            {'name': 'canonical_decision_execution_verification_evidence_e2e', 'state': 'open', 'required_for': 'production_ready'},
            {'name': 'provider_lifecycle_e2e_with_approval_gated_write', 'state': 'open', 'required_for': 'live_write'},
            {'name': 'sealed_effects_scan_green', 'state': 'open', 'required_for': 'production_ready'},
            {'name': 'server_health_green', 'state': 'open', 'required_for': 'staging_operational'},
        ]
        return {'rows': rows, 'stop_condition_rows': rows, 'stop_conditions': rows, 'status': 'not_closed'}

    def build_live_widget_bundle(self, *, overview_payload: Mapping[str, Any]) -> dict[str, Any]:
        del overview_payload
        widgets = [{'id': 'risk-summary', 'status': 'advisory'}, {'id': 'stop-conditions', 'status': 'open'}]
        return {'polling': {'enabled': True, 'interval_seconds': 30}, 'widgets': widgets, 'widget_rows': widgets, 'mode': PLATFORM_ADMIN_RUNTIME_MODE}

    def build_visual_conflict_map(self) -> dict[str, Any]:
        rows = self._scan()[4]
        return {'conflicts': rows, 'conflict_rows': rows, 'visual_conflict_map': RiskProjectionLayer(self.repo_root).build_visual_conflict_map(conflict_rows=rows), 'status': 'representative_scan'}

    def build_widget_runtime(self, *, tenant_id: str, business_id: str) -> dict[str, Any]:
        return {
            'tenant_id': tenant_id,
            'business_id': business_id,
            'runtime': PLATFORM_ADMIN_RUNTIME_MODE,
            'live_ready': False,
            'reason': 'widget runtime is advisory until backed by live runtime evidence and green gates',
        }

    def save_dashboard_layout(self, *, tenant_id: str, layout: Mapping[str, Any]) -> dict[str, Any]:
        normalized = dict(layout or {})
        normalized.setdefault('mode', 'drag_drop_dashboard')
        saved = self.layout_store.write_layout(tenant_id=tenant_id, layout=normalized) if self.layout_store is not None else None
        return {'tenant_id': tenant_id, 'saved': saved is not None, 'layout': normalized if saved is None else saved['layout'], 'layout_rows': tuple(normalized.get('widgets') or ()), 'runtime_mode': PLATFORM_ADMIN_RUNTIME_MODE}

    def build_remediation_workflow(self, *, file_path: str, risk_type: str = '') -> dict[str, Any]:
        target = (self.repo_root / file_path).resolve()
        if not target.is_relative_to(self.repo_root) or target.suffix != '.py' or not target.is_file():
            raise ValueError('repository Python source required')
        workflow = RemediationWorkflowAssembler(self.repo_root).build_remediation_workflow(
            file_path=target.relative_to(self.repo_root).as_posix(),
            risk_rows=self.build_risk_registry()['risk_rows'],
            risk_type=risk_type,
        )
        return workflow

    def build_remediation_run(self, *, file_path: str, risk_type: str = '') -> dict[str, Any]:
        workflow = self.build_remediation_workflow(file_path=file_path, risk_type=risk_type)
        target = (self.repo_root / workflow['file_path']).resolve()
        if target.is_relative_to(self.repo_root) and target.suffix == '.py' and target.is_file():
            from hashlib import sha256

            from scripts.ci.repository_sources import read_python_source

            workflow['source_sha256'] = sha256(read_python_source(target).encode('utf-8')).hexdigest()
            workflow['source_path'] = workflow['file_path']
        return {**workflow, 'status': 'manual_review_required', 'patch_code': None,
                'reason': 'No verified repository diff or tests; refuse pretend patch execution.',
                'next_step': 'inspect file, prepare real diff, run targeted tests, then full gate'}


__all__ = ['CANON_PLATFORM_CONTROL_CENTER_SERVICE', 'PLATFORM_ADMIN_RUNTIME_MODE', 'PlatformControlCenterService']
