"""Billing route owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from click_economics.public_api import (
    build_click_billing_collection_preview_from_client_outcome,
    build_click_billing_execution_record_from_client_outcome,
    build_click_billing_handoff_record_from_client_outcome,
    build_click_billing_invoice_preview_from_client_outcome,
)
from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import audit_read_model, export_read_model, project_record


def get_click_billing_invoice_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_invoice_preview_from_client_outcome, order_id, lead_id,
        'click_billing_invoice', ('click_economics', 'billing'), (
            'tenant_id', 'business_id', 'entity_id', 'invoice_id', 'currency',
            'total_minor', 'status', 'blockers', 'lifecycle_stages', 'evidence_refs',
            'ready_for_export', 'invoice_preview',
        ), include_lifecycle=True,
    )

def export_click_billing_invoice_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_invoice_truth(order_id=order_id, lead_id=lead_id), 'click_billing_invoice', order_id)

def get_click_billing_invoice_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_invoice_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_invoice') or {}
    return audit_read_model(read_model, 'click_billing_invoice_audit', order_id, {
        'domains_with_evidence': ('click_billing_invoice',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'invoice_preview_ready': bool(payload.get('invoice_preview')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })

def get_click_billing_collection_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_collection_preview_from_client_outcome, order_id, lead_id,
        'click_billing_collection', ('click_economics', 'billing'), (
            'tenant_id', 'business_id', 'entity_id', 'invoice_id', 'provider_name',
            'currency', 'total_minor', 'collectible_amount_minor', 'status', 'blockers',
            'lifecycle_stages', 'evidence_refs', 'ready_for_export', 'collection_preview',
        ), include_lifecycle=True,
    )

def export_click_billing_collection_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_collection_truth(order_id=order_id, lead_id=lead_id), 'click_billing_collection', order_id)

def get_click_billing_collection_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_collection_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_collection') or {}
    return audit_read_model(read_model, 'click_billing_collection_audit', order_id, {
        'domains_with_evidence': ('click_billing_collection',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'collection_preview_ready': bool(payload.get('collection_preview')),
        'provider_name': str(payload.get('provider_name') or ''),
    })

def get_click_billing_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_execution_record_from_client_outcome, order_id, lead_id,
        'click_billing_execution', ('click_economics', 'billing'), (
            'tenant_id', 'business_id', 'entity_id', 'invoice_id', 'provider_name',
            'currency', 'total_minor', 'collected_amount_minor', 'status', 'blockers',
            'lifecycle_stages', 'evidence_refs', 'ready_for_export', 'execution_result',
        ), include_lifecycle=True,
    )

def export_click_billing_execution_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_execution_truth(order_id=order_id, lead_id=lead_id), 'click_billing_execution', order_id)

def get_click_billing_execution_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_execution_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_execution') or {}
    return audit_read_model(read_model, 'click_billing_execution_audit', order_id, {
        'domains_with_evidence': ('click_billing_execution',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'execution_ready': str(payload.get('status') or '') == 'executed',
        'provider_name': str(payload.get('provider_name') or ''),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })

def get_click_billing_lifecycle(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    return project_record(handlers, build_click_billing_handoff_record_from_client_outcome, order_id, lead_id,
        'click_billing_lifecycle', ('click_economics',), (
            'tenant_id', 'business_id', 'entity_id', 'status', 'blockers',
            'lifecycle_stages', 'ready_for_export', 'evidence_refs', 'handoff_contract',
        ), include_lifecycle=True,
    )

def export_click_billing_lifecycle(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_billing_lifecycle(order_id=order_id, lead_id=lead_id), 'click_billing_lifecycle', order_id)

def get_click_billing_lifecycle_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_billing_lifecycle(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    payload = (read_model.truth or {}).get('click_billing_lifecycle') or {}
    return audit_read_model(read_model, 'click_billing_lifecycle_audit', order_id, {
        'domains_with_evidence': ('click_billing_lifecycle',) if tuple(payload.get('evidence_refs') or ()) else tuple(),
        'handoff_ready': bool(payload.get('handoff_contract')),
        'blocker_count': len(tuple(payload.get('blockers') or ())),
    })
