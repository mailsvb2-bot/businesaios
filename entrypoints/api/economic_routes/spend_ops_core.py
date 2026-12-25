"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import (
    audit_read_model,
    export_read_model,
    project_manifest,
    project_record,
)
from runtime.economic_core import (
    build_spend_truth_fragment,
    build_spend_truth_snapshot_from_client_outcome,
)
from spend.public_api import (
    build_spend_manifest_from_client_outcome,
    build_spend_source_fact_from_client_outcome,
    build_spend_source_ingress_record_from_client_outcome,
    build_spend_source_manifest_from_client_outcome,
)


def get_spend_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    truth, _recon, _order, _lifecycle, _corrected = payloads
    spend_truth = build_spend_truth_snapshot_from_client_outcome(truth_snapshot=truth)
    spend_fragment = build_spend_truth_fragment(spend_snapshot=spend_truth)
    read_model = handlers.admin_read_service.build_read_model(
        scope_type='spend',
        scope_id=order_id,
        tenant_id=spend_fragment.tenant_id,
        business_id=spend_fragment.business_id,
        truth_payload={'spend': spend_truth},
        truth_fragment=spend_fragment,
        fragments=(),
        extra_widgets=(
            {'widget_id': 'economic_spend_widget', 'kind': 'economic_spend', 'payload': spend_truth},
            {'widget_id': 'economic_spend_owner_widget', 'kind': 'economic_spend_owner', 'payload': spend_truth},
            {'widget_id': 'economic_spend_manifest_widget', 'kind': 'economic_spend_manifest', 'payload': build_spend_manifest_from_client_outcome(truth_snapshot=truth)},
        ),
    )
    return EconomicTruthResponse(found=True, **read_model)


def export_spend_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_truth(order_id=order_id, lead_id=lead_id), 'spend', order_id)


def get_spend_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    return audit_read_model(read_model, 'spend_audit', order_id, {
        'domains_with_evidence': ('spend',),
        'spend_fact_ready': int(((read_model.truth or {}).get('spend') or {}).get('spend_total_minor') or 0) > 0,
    })


def get_spend_manifest(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_manifest(handlers, build_spend_manifest_from_client_outcome, order_id, lead_id, 'spend')


def get_spend_source_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_spend_source_fact_from_client_outcome, order_id, lead_id,
        'spend_source', ('spend_source',), (
            'tenant_id', 'business_id', 'entity_id', 'source_channel', 'source_kind',
            'tracking_token', 'click_id', 'session_id', 'status', 'issues',
            'evidence_refs', 'ready_for_export',
        ),
    )


def export_spend_source_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_source_truth(order_id=order_id, lead_id=lead_id), 'spend_source', order_id)


def get_spend_source_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_source_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    manifest = build_spend_source_manifest_from_client_outcome(truth_snapshot=((read_model.truth or {}).get('spend_source') or {}))
    return EconomicTruthResponse(
        found=True,
        scope_type='spend_source_audit',
        scope_id=order_id,
        tenant_id=str(read_model.tenant_id),
        business_id=str(read_model.business_id),
        truth={'audit_provenance': manifest},
        snapshot=read_model.snapshot,
        widgets=read_model.widgets,
    )


def get_spend_source_manifest(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_manifest(handlers, build_spend_source_manifest_from_client_outcome, order_id, lead_id, 'spend_source')


def get_spend_source_ingress_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_spend_source_ingress_record_from_client_outcome, order_id, lead_id,
        'spend_source_ingress', ('spend_source',), (
            'tenant_id', 'business_id', 'entity_id', 'source_channel', 'source_kind',
            'tracking_token', 'click_id', 'session_id', 'status', 'blockers',
            'lifecycle_stages', 'evidence_refs', 'ready_for_export',
        ),
    )


def export_spend_source_ingress_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_source_ingress_truth(order_id=order_id, lead_id=lead_id), 'spend_source_ingress', order_id)


def get_spend_source_ingress_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_source_ingress_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('spend_source_ingress') or {}
    return audit_read_model(read_model, 'spend_source_ingress_audit', order_id, {
        'domains_with_evidence': ('spend_source_ingress',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'ingress_ready': str(payload.get('status') or '') == 'ready',
        'ready_for_export': bool(payload.get('ready_for_export')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })
