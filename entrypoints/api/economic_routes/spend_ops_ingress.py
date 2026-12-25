"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import audit_read_model, export_read_model, project_record
from runtime.economic_execution import build_spend_runtime_execution_contract
from spend.public_api import (
    build_spend_external_ingress_batch_from_client_outcome,
    build_spend_external_ingress_runtime_request_from_client_outcome,
    build_spend_ingress_envelope_from_client_outcome,
)


def get_spend_ingress_envelope_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_spend_ingress_envelope_from_client_outcome, order_id, lead_id,
        'spend_ingress_envelope', ('spend', 'spend_source'), (
            'tenant_id', 'business_id', 'entity_id', 'amount_minor', 'currency',
            'source_channel', 'source_kind', 'tracking_token', 'click_id', 'session_id',
            'status', 'blockers', 'lifecycle_stages', 'evidence_refs', 'ready_for_export',
        ),
    )


def export_spend_ingress_envelope_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_ingress_envelope_truth(order_id=order_id, lead_id=lead_id), 'spend_ingress_envelope', order_id)


def get_spend_ingress_envelope_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_ingress_envelope_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('spend_ingress_envelope') or {}
    return audit_read_model(read_model, 'spend_ingress_envelope_audit', order_id, {
        'payload': payload,
        'domains_with_evidence': ('spend_ingress_envelope',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'evidence_ref_count': len(tuple(payload.get('evidence_refs') or ())),
    })


def get_spend_external_ingress_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_spend_external_ingress_batch_from_client_outcome, order_id, lead_id,
        'spend_external_ingress', ('spend', 'spend_source'), (
            'tenant_id', 'business_id', 'entity_id', 'batch_id', 'amount_minor',
            'currency', 'source_channel', 'source_kind', 'status', 'blockers',
            'lifecycle_stages', 'evidence_refs', 'ready_for_export', 'batch_payload',
        ),
    )


def export_spend_external_ingress_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_external_ingress_truth(order_id=order_id, lead_id=lead_id), 'spend_external_ingress', order_id)


def get_spend_external_ingress_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_external_ingress_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('spend_external_ingress') or {}
    return audit_read_model(read_model, 'spend_external_ingress_audit', order_id, {
        'domains_with_evidence': ('spend_external_ingress',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'external_batch_ready': bool(payload.get('batch_payload')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })


def get_spend_external_runtime_request_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_spend_external_ingress_runtime_request_from_client_outcome, order_id, lead_id,
        'spend_external_runtime_request', ('spend', 'spend_source'), (
            'tenant_id', 'business_id', 'entity_id', 'batch_id', 'amount_minor',
            'currency', 'status', 'blockers', 'lifecycle_stages', 'evidence_refs',
            'ready_for_export', 'runtime_request',
        ),
    )


def export_spend_external_runtime_request_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_external_runtime_request_truth(order_id=order_id, lead_id=lead_id), 'spend_external_runtime_request', order_id)


def get_spend_external_runtime_request_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_external_runtime_request_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('spend_external_runtime_request') or {}
    return audit_read_model(read_model, 'spend_external_runtime_request_audit', order_id, {
        'domains_with_evidence': ('spend_external_runtime_request',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'runtime_request_ready': bool(payload.get('runtime_request')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })


def get_spend_external_sealed_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    runtime_read = handlers.get_spend_external_runtime_request_truth(order_id=order_id, lead_id=lead_id)
    if not runtime_read.found:
        return EconomicTruthResponse(found=False)
    runtime_payload = ((runtime_read.truth or {}).get('spend_external_runtime_request') or {})
    contract = build_spend_runtime_execution_contract(runtime_payload)
    payload = {
        'status': contract['status'], 'blockers': contract['blockers'], 'lifecycle_stages': contract['lifecycle_stages'],
        'idempotency_key': contract['idempotency_key'], 'transport_owner': contract['transport_owner'], 'dispatch_owner': contract['dispatch_owner'],
        'execution_kind': contract['execution_kind'], 'execution_payload': contract['payload'],
        'batch_id': str(runtime_payload.get('batch_id') or ''), 'evidence_refs': tuple(runtime_payload.get('evidence_refs') or ()),
        'ready_for_export': contract['status'] == 'ready',
    }
    return EconomicTruthResponse(found=True, scope_type='spend_external_sealed_execution', scope_id=order_id, tenant_id=str(runtime_read.tenant_id), business_id=str(runtime_read.business_id), truth={'spend_external_sealed_execution': payload}, snapshot={'scope_type': 'spend_external_sealed_execution', 'scope_id': order_id, 'domains': ('spend','spend_source'), 'ready_for_export': contract['status'] == 'ready'}, widgets=({'widget_id': 'economic_spend_external_sealed_execution_widget', 'kind': 'economic_spend_external_sealed_execution', 'payload': payload},))


def export_spend_external_sealed_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_spend_external_sealed_execution_truth(order_id=order_id, lead_id=lead_id), 'spend_external_sealed_execution', order_id)


def get_spend_external_sealed_execution_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_spend_external_sealed_execution_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('spend_external_sealed_execution') or {}
    return audit_read_model(read_model, 'spend_external_sealed_execution_audit', order_id, {
        'domains_with_evidence': ('spend_external_sealed_execution',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'sealed_execution_ready': bool(payload.get('execution_payload')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })
