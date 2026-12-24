"""Billing route owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from click_economics.public_api import (
    build_click_billing_provider_dispatch_from_client_outcome,
    build_click_billing_settlement_record_from_client_outcome,
)
from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import audit_read_model, export_read_model, project_record
from runtime.economic_execution import build_click_provider_dispatch_execution_contract


def get_click_billing_settlement_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_settlement_record_from_client_outcome, order_id, lead_id,
        'click_billing_settlement', ('click_economics', 'billing'), (
            'tenant_id', 'business_id', 'entity_id', 'invoice_id', 'provider_name',
            'currency', 'collected_amount_minor', 'settled_amount_minor', 'status', 'blockers',
            'lifecycle_stages', 'evidence_refs', 'ready_for_export', 'settlement_result',
        ), include_lifecycle=True,
    )

def export_click_billing_settlement_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_settlement_truth(order_id=order_id, lead_id=lead_id), 'click_billing_settlement', order_id)

def get_click_billing_settlement_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_settlement_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_settlement') or {}
    return audit_read_model(read_model, 'click_billing_settlement_audit', order_id, {
        'domains_with_evidence': ('click_billing_settlement',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'settlement_ready': bool(payload.get('settlement_result')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })

def get_click_billing_provider_dispatch_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_provider_dispatch_from_client_outcome, order_id, lead_id,
        'click_billing_provider_dispatch', ('click_economics', 'billing'), (
            'tenant_id', 'business_id', 'entity_id', 'invoice_id', 'provider_name',
            'currency', 'settled_amount_minor', 'status', 'blockers', 'lifecycle_stages',
            'evidence_refs', 'ready_for_export', 'provider_dispatch',
        ), include_lifecycle=True,
    )

def export_click_billing_provider_dispatch_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_provider_dispatch_truth(order_id=order_id, lead_id=lead_id), 'click_billing_provider_dispatch', order_id)

def get_click_billing_provider_dispatch_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_provider_dispatch_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_provider_dispatch') or {}
    return audit_read_model(read_model, 'click_billing_provider_dispatch_audit', order_id, {
        'domains_with_evidence': ('click_billing_provider_dispatch',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'provider_dispatch_ready': bool(payload.get('provider_dispatch')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })

def get_click_billing_sealed_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    dispatch_read = handlers.get_click_billing_provider_dispatch_truth(order_id=order_id, lead_id=lead_id)
    if not dispatch_read.found:
        return EconomicTruthResponse(found=False)
    dispatch_payload = ((dispatch_read.truth or {}).get('click_billing_provider_dispatch') or {})
    contract = build_click_provider_dispatch_execution_contract(dispatch_payload)
    payload = {
        'status': contract['status'], 'blockers': contract['blockers'], 'lifecycle_stages': contract['lifecycle_stages'],
        'idempotency_key': contract['idempotency_key'], 'transport_owner': contract['transport_owner'], 'dispatch_owner': contract['dispatch_owner'],
        'execution_kind': contract['execution_kind'], 'execution_payload': contract['payload'],
        'invoice_id': str(dispatch_payload.get('invoice_id') or ''), 'provider_name': str(dispatch_payload.get('provider_name') or ''),
        'evidence_refs': tuple(dispatch_payload.get('evidence_refs') or ()), 'ready_for_export': contract['status'] == 'ready',
    }
    return EconomicTruthResponse(found=True, scope_type='click_billing_sealed_execution', scope_id=order_id, tenant_id=str(dispatch_read.tenant_id), business_id=str(dispatch_read.business_id), truth={'click_billing_sealed_execution': payload}, snapshot={'scope_type': 'click_billing_sealed_execution', 'scope_id': order_id, 'domains': ('click_economics','billing'), 'ready_for_export': contract['status'] == 'ready'}, widgets=({'widget_id': 'economic_click_billing_sealed_execution_widget', 'kind': 'economic_click_billing_sealed_execution', 'payload': payload},))

def export_click_billing_sealed_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_sealed_execution_truth(order_id=order_id, lead_id=lead_id), 'click_billing_sealed_execution', order_id)

def get_click_billing_sealed_execution_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_sealed_execution_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_sealed_execution') or {}
    return audit_read_model(read_model, 'click_billing_sealed_execution_audit', order_id, {
        'domains_with_evidence': ('click_billing_sealed_execution',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'sealed_execution_ready': bool(payload.get('execution_payload')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })
