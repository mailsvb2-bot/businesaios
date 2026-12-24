"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from typing import Any

from click_economics.public_api import (
    build_click_billing_settlement_record_from_client_outcome,
)
from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.client_outcome import _build_economic_truth
from entrypoints.api.economic_routes.payloads import export_read_model, project_summary_widgets
from runtime.economic_core import (
    build_billing_truth_snapshot_from_client_outcome,
    build_click_economics_truth_snapshot_from_client_outcome,
    build_cross_domain_reconciliation_snapshot,
    build_spend_truth_snapshot_from_client_outcome,
)
from spend.public_api import (
    build_spend_external_ingress_batch_from_client_outcome,
    build_spend_source_fact_from_client_outcome,
)


def _build_business_truth(handlers, *, order_id: str, lead_id: str) -> dict[str, Any] | None:
    return _build_economic_truth(handlers, order_id=order_id, lead_id=lead_id, business_scope=True)


def get_business_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_business_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return EconomicTruthResponse(found=True, **read_model)

def export_business_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    read_model = handlers._build_business_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicExportResponse(found=False)
    return export_read_model(EconomicTruthResponse(found=True, **read_model), 'business', str(read_model['scope_id']))

def get_business_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_business_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return project_summary_widgets(read_model, 'business_audit', str(read_model.get('scope_id') or ''), 'audit_provenance')

def get_business_anomalies(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_business_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return project_summary_widgets(read_model, 'business_anomalies', str(read_model.get('scope_id') or ''), 'anomaly')

def get_business_cross_domain_reconciliation(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    truth, _recon, _order, lifecycle, corrected_economics = payloads
    billing_truth = build_billing_truth_snapshot_from_client_outcome(truth_snapshot=truth, corrected_economics=corrected_economics)
    click_truth = build_click_economics_truth_snapshot_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    spend_truth = build_spend_truth_snapshot_from_client_outcome(truth_snapshot=truth)
    spend_source = build_spend_source_fact_from_client_outcome(truth_snapshot=truth)
    spend_external = build_spend_external_ingress_batch_from_client_outcome(truth_snapshot=truth)
    spend_runtime_request = (handlers.get_spend_external_runtime_request_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('spend_external_runtime_request', {})
    click_collection = (handlers.get_click_billing_collection_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('click_billing_collection', {})
    click_execution = (handlers.get_click_billing_execution_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('click_billing_execution', {})
    click_settlement = build_click_billing_settlement_record_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    click_provider_dispatch = (handlers.get_click_billing_provider_dispatch_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('click_billing_provider_dispatch', {})
    click_sealed_execution = (handlers.get_click_billing_sealed_execution_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('click_billing_sealed_execution', {})
    spend_sealed_execution = (handlers.get_spend_external_sealed_execution_truth(order_id=order_id, lead_id=lead_id).truth or {}).get('spend_external_sealed_execution', {})
    payload = build_cross_domain_reconciliation_snapshot(
        client_outcome_truth=truth,
        billing_truth=billing_truth,
        click_truth=click_truth,
        spend_truth=spend_truth,
        spend_source={
            'status': spend_source.status,
            'tracking_token': spend_source.tracking_token,
            'click_id': spend_source.click_id,
            'session_id': spend_source.session_id,
            'external_batch_status': spend_external.status,
        },
        click_collection={
            'collection_preview': click_collection.get('collection_preview'),
            'execution_result': click_execution.get('execution_result'),
            'settlement_result': click_settlement.settlement_result,
        },
        click_provider_dispatch={
            'provider_dispatch': click_provider_dispatch.get('provider_dispatch'),
        },
        spend_runtime_request={
            'runtime_request': spend_runtime_request.get('runtime_request'),
        },
        click_sealed_execution={
            'status': click_sealed_execution.get('status'),
            'execution_payload': click_sealed_execution.get('execution_payload'),
        },
        spend_sealed_execution={
            'status': spend_sealed_execution.get('status'),
            'execution_payload': spend_sealed_execution.get('execution_payload'),
        },
    )
    return EconomicTruthResponse(found=True, scope_type='business_cross_domain_reconciliation', scope_id=order_id, tenant_id=str(truth.get('tenant_id') or ''), business_id=str(truth.get('business_id') or ''), truth={'cross_domain_reconciliation': payload}, snapshot={'scope_type': 'business_cross_domain_reconciliation', 'scope_id': order_id, 'domains': ('client_outcome','billing','click_economics','spend'), 'ready_for_export': bool(payload.get('consistent'))}, widgets=({'widget_id': 'economic_cross_domain_reconciliation_widget', 'kind': 'economic_cross_domain_reconciliation', 'payload': payload},))
