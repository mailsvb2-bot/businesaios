from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .contracts import AgentBlueprint, BuildRequest, DiscoveryReport, ProcessBaseline
from .owner_projection import blueprint_card, opportunity_card, roi_card
from .ports import (
    BlueprintLedger,
    ProcessDecisionBindingStore,
    ProcessEvidenceRecorder,
    TrustedMeasurementSource,
    TrustedProcessEvidenceSource,
)
from .service import DiscoverBuildMeasureService


class ProcessWorkspaceError(RuntimeError):
    def __init__(self, code: str, status_code: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def _clean_sequence(value: Any, *, code: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        raise ProcessWorkspaceError(code)
    return tuple(str(item).strip() for item in value if str(item).strip())


@dataclass(frozen=True)
class CanonicalProcessWorkspace:
    """Fail-closed owner facade over canonical evidence and ledgers."""

    service: DiscoverBuildMeasureService
    evidence_source: TrustedProcessEvidenceSource
    blueprint_ledger: BlueprintLedger
    measurement_source: TrustedMeasurementSource
    evidence_recorder: ProcessEvidenceRecorder | None = None
    decision_binding_store: ProcessDecisionBindingStore | None = None

    def record_observation(self, *, tenant_id: str, business_id: str, user_id: str | None, payload: Mapping[str, Any], request_id: str | None = None) -> dict[str, object]:
        if self.evidence_recorder is None:
            raise ProcessWorkspaceError("process_evidence_recorder_unavailable", 503)
        try:
            item = self.evidence_recorder.record_owner_observation(
                tenant_id=tenant_id, business_id=business_id, user_id=user_id, payload=dict(payload), request_id=request_id,
            )
        except (TypeError, ValueError) as exc:
            raise ProcessWorkspaceError(str(exc) or "invalid_process_observation", 422) from exc
        return {
            "tenant_id": tenant_id, "business_id": business_id, "status": "recorded", "evidence_id": item.evidence_id, "process_key": item.process_key,
            "occurred_at": item.occurred_at.isoformat(), "source": item.source, "trust_weight": item.trust_weight,
        }

    def suggest_observations(self, *, tenant_id: str, business_id: str) -> dict[str, object]:
        suggest = getattr(self.evidence_source, "suggest_observations", None)
        rows = suggest(tenant_id=tenant_id, business_id=business_id) if callable(suggest) else []
        return {"tenant_id": tenant_id, "business_id": business_id, "suggestions": rows, "status": "ok" if rows else "no_confirmed_events", "writes": "owner_confirms_each"}

    def _report(self, *, tenant_id: str, business_id: str) -> DiscoveryReport | None:
        observations = self.evidence_source.load_process_observations(tenant_id=tenant_id, business_id=business_id)
        try:
            return self.service.discover(observations) if observations else None
        except ValueError as exc:
            raise ProcessWorkspaceError("invalid_or_conflicting_process_evidence", 409) from exc

    def discover(self, *, tenant_id: str, business_id: str) -> dict[str, object]:
        scope = {"tenant_id": tenant_id, "business_id": business_id}
        report = self._report(**scope)
        bound = self.decision_binding_store.bound_blueprints(**scope) if self.decision_binding_store else None
        saved = [self._plan(self._validate_record(scope, blueprint, baseline)) | {"decision_recorded": (blueprint.blueprint_id, blueprint.baseline_fingerprint) in bound if bound is not None and not any(bid == blueprint.blueprint_id and fp != blueprint.baseline_fingerprint for bid, fp in bound) else None}
                 for blueprint, baseline in self.blueprint_ledger.history(**scope)]
        if report is None:
            return {**scope, "opportunities": [], "rejected": [], "saved_blueprints": saved, "status": "insufficient_process_evidence"}
        return {
            **scope, "saved_blueprints": saved, "generated_at": report.generated_at.isoformat(),
            "opportunities": [opportunity_card(item) for item in report.opportunities],
            "rejected": [opportunity_card(item) for item in report.rejected_processes], "status": "ok",
        }

    def build(self, *, tenant_id: str, business_id: str, opportunity_id: str, payload: Mapping[str, Any]) -> dict[str, object]:
        report = self._report(tenant_id=tenant_id, business_id=business_id)
        if report is None:
            raise ProcessWorkspaceError("process_evidence_not_found", 404)
        opportunity = next((item for item in report.opportunities if item.opportunity_id == opportunity_id), None)
        if opportunity is None:
            raise ProcessWorkspaceError("eligible_opportunity_not_found", 404)
        try:
            request = BuildRequest(
                owner_goal=str(payload.get("owner_goal") or "").strip(),
                requested_capabilities=_clean_sequence(
                    payload.get("requested_capabilities"), code="requested_capabilities_must_be_array"
                ),
                expected_coverage=float(payload.get("expected_coverage", 0.5)),
                setup_cost_minor=int(payload["setup_cost_minor"]) if payload.get("setup_cost_minor") is not None else None,
                currency=str(payload.get("currency") or "").strip() or None,
                success_metrics=_clean_sequence(payload.get("success_metrics"), code="success_metrics_must_be_array"),
            )
            blueprint = self.service.build(opportunity, request)
        except ProcessWorkspaceError:
            raise
        except (TypeError, ValueError) as exc:
            raise ProcessWorkspaceError("invalid_blueprint_request") from exc
        self.blueprint_ledger.save(blueprint=blueprint, baseline=opportunity.baseline)
        return self._plan(blueprint)

    def _plan(self, blueprint: AgentBlueprint) -> dict[str, object]:
        advisory = self.service.decisioncore_payload(blueprint)
        return {"tenant_id": blueprint.tenant_id, "business_id": blueprint.business_id, "blueprint": blueprint_card(blueprint),
                "decisioncore_advisory": advisory, "decisioncore_goal": str(advisory["objective"]),
                "execution_created": False, "approval_created": False, "measurement_ready": False}

    def _validate_record(self, scope: Mapping[str, str], blueprint: AgentBlueprint, baseline: ProcessBaseline) -> AgentBlueprint:
        if blueprint.tenant_id != scope["tenant_id"] or blueprint.business_id != scope["business_id"]:
            raise ProcessWorkspaceError("blueprint_scope_mismatch", 403)
        if blueprint.executable:
            raise ProcessWorkspaceError("blueprint_integrity_failed", 409)
        if (baseline.tenant_id, baseline.business_id, baseline.process_key, baseline.evidence_fingerprint) != (blueprint.tenant_id, blueprint.business_id, blueprint.process_key, blueprint.baseline_fingerprint) or not blueprint.baseline_fingerprint:
            raise ProcessWorkspaceError("blueprint_baseline_fingerprint_mismatch", 409)
        return blueprint

    def _record(self, *, blueprint_id: str, **scope: str) -> tuple[AgentBlueprint, ProcessBaseline]:
        record = self.blueprint_ledger.get(blueprint_id=blueprint_id, **scope)
        if record is None:
            raise ProcessWorkspaceError("blueprint_not_found", 404)
        return self._validate_record(scope, *record), record[1]

    def decision_request(self, *, tenant_id: str, business_id: str, blueprint_id: str) -> dict[str, object]:
        blueprint, _ = self._record(tenant_id=tenant_id, business_id=business_id, blueprint_id=blueprint_id)
        advisory = self.service.decisioncore_payload(blueprint)
        return {
            "blueprint_id": blueprint.blueprint_id,
            "baseline_fingerprint": blueprint.baseline_fingerprint,
            "objective": str(advisory["objective"]),
            "metadata": dict(advisory["metadata"]),
        }

    def bind_decision_result(self, *, tenant_id: str, business_id: str, blueprint_id: str, result: Mapping[str, Any]) -> dict[str, object]:
        blueprint, _ = self._record(tenant_id=tenant_id, business_id=business_id, blueprint_id=blueprint_id)
        if self.decision_binding_store is None:
            raise ProcessWorkspaceError("process_decision_binding_unavailable", 503)
        try:
            return self.decision_binding_store.record_decision_result(
                tenant_id=tenant_id, business_id=business_id, blueprint=blueprint, result=dict(result),
            )
        except (TypeError, ValueError) as exc:
            raise ProcessWorkspaceError(str(exc) or "process_decision_binding_failed", 409) from exc

    @staticmethod
    def _pending_measurement(tenant_id: str, business_id: str, blueprint_id: str, status: str) -> dict[str, object]:
        return {"tenant_id": tenant_id, "business_id": business_id, "blueprint_id": blueprint_id,
                "status": status, "measurement": None, "measurement_ready": False}

    def measure(self, *, tenant_id: str, business_id: str, blueprint_id: str) -> dict[str, object]:
        blueprint, baseline = self._record(tenant_id=tenant_id, business_id=business_id, blueprint_id=blueprint_id)
        intervention = self.measurement_source.load_intervention_proof(
            tenant_id=tenant_id, business_id=business_id, blueprint=blueprint
        )
        if intervention is None or not intervention.server_validated or not intervention.execution_verified:
            return self._pending_measurement(tenant_id, business_id, blueprint_id, "intervention_not_verified")
        after = self.measurement_source.load_after_observations(
            tenant_id=tenant_id, business_id=business_id, blueprint=blueprint, intervention=intervention
        )
        if not after:
            return self._pending_measurement(tenant_id, business_id, blueprint_id, "insufficient_after_evidence")
        spend = self.measurement_source.load_intervention_spend(
            tenant_id=tenant_id, business_id=business_id, blueprint=blueprint, intervention=intervention
        )
        comparison = self.measurement_source.load_comparison_evidence(
            tenant_id=tenant_id, business_id=business_id, blueprint=blueprint, intervention=intervention
        )
        try:
            report = self.service.measure(
                blueprint=blueprint,
                baseline=baseline,
                intervention=intervention,
                after_observations=after,
                spend=spend,
                comparison=comparison,
            )
        except ValueError as exc:
            raise ProcessWorkspaceError("measurement_evidence_integrity_failed", 409) from exc
        return {
            "tenant_id": tenant_id, "business_id": business_id, "blueprint_id": blueprint_id,
            "status": "ok",
            "measurement": roi_card(report),
            "measurement_ready": True,
        }
