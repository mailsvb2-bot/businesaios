"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from typing import Any

from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import export_read_model, project_summary_widgets
from runtime.economic_core import (
    build_acquisition_truth_fragment,
    build_acquisition_truth_snapshot_from_client_outcome,
    build_anomaly_truth_fragment,
    build_anomaly_truth_snapshot,
    build_attribution_truth_fragment,
    build_attribution_truth_snapshot_from_client_outcome,
    build_audit_provenance_fragment,
    build_audit_provenance_snapshot,
    build_billing_truth_fragment,
    build_billing_truth_snapshot_from_client_outcome,
    build_click_economics_truth_fragment,
    build_click_economics_truth_snapshot_from_client_outcome,
    build_client_outcome_truth_fragment,
    build_export_readiness_fragment,
    build_export_readiness_snapshot,
    build_spend_truth_fragment,
    build_spend_truth_snapshot_from_client_outcome,
)


def _build_economic_truth(handlers, *, order_id: str, lead_id: str, business_scope: bool) -> dict[str, Any] | None:
    """One read-model composition for order and business scopes; preserve their distinct billing evidence."""
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return None
    truth, recon, _order, lifecycle, corrected_economics = payloads
    fragment = build_client_outcome_truth_fragment(truth_snapshot=truth)
    billing_truth = build_billing_truth_snapshot_from_client_outcome(truth_snapshot=truth, corrected_economics=corrected_economics)
    acquisition_truth = build_acquisition_truth_snapshot_from_client_outcome(truth_snapshot=truth)
    attribution_truth = build_attribution_truth_snapshot_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    click_truth = build_click_economics_truth_snapshot_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    spend_truth = build_spend_truth_snapshot_from_client_outcome(truth_snapshot=truth)
    anomaly_truth = build_anomaly_truth_snapshot(reconciliation=recon, billing_snapshot=billing_truth, attribution_snapshot=attribution_truth)
    readiness_truth = build_export_readiness_snapshot(reconciliation=recon, anomaly_snapshot=anomaly_truth)
    fragments = (
        *((build_billing_truth_fragment(billing_snapshot=billing_truth),) if business_scope else ()),
        build_acquisition_truth_fragment(acquisition_snapshot=acquisition_truth),
        build_attribution_truth_fragment(attribution_snapshot=attribution_truth),
        build_click_economics_truth_fragment(click_snapshot=click_truth),
        build_spend_truth_fragment(spend_snapshot=spend_truth),
        build_anomaly_truth_fragment(anomaly_snapshot=anomaly_truth),
        build_export_readiness_fragment(export_readiness_snapshot=readiness_truth),
    )
    audit_truth = build_audit_provenance_snapshot(truth_payload=truth, fragments=(fragment, *fragments))
    audit_fragment = build_audit_provenance_fragment(audit_snapshot=audit_truth)
    domain_truth = {
        'client_outcome': truth, 'billing': billing_truth, 'acquisition': acquisition_truth,
        'attribution': attribution_truth, 'click_economics': click_truth, 'spend': spend_truth,
        'anomaly': anomaly_truth, 'export_readiness': readiness_truth, 'audit_provenance': audit_truth,
    }
    truth_payload = truth
    widgets = []
    if business_scope:
        truth_payload = {
            'business_id': fragment.business_id, 'tenant_id': fragment.tenant_id,
            'scope_order_id': order_id, 'domains': domain_truth,
        }
        widgets.append({
            'widget_id': 'economic_domain_summary', 'kind': 'domain_summary',
            'payload': {
                'domains': tuple(domain_truth),
                'billing_status': billing_truth.get('billing_status'),
                'invoice_id': billing_truth.get('invoice_id'),
                'refund_total_minor': billing_truth.get('refund_total_minor'),
            },
        })
    for name, payload in (
        ('acquisition', {key: truth.get(key) for key in ('acquisition_cost', 'cac', 'source_channel')}),
        ('attribution', attribution_truth), ('click', click_truth),
        ('click_billable', click_truth.get('click_billable_fact')),
        ('spend', spend_truth), ('spend_owner', spend_truth),
        ('anomaly', anomaly_truth), ('export_readiness', readiness_truth), ('audit_provenance', audit_truth),
    ):
        widgets.append({'widget_id': f'economic_{name}_widget', 'kind': f'economic_{name}', 'payload': payload})
    return handlers.admin_read_service.build_read_model(
        scope_type='business' if business_scope else 'client_outcome',
        scope_id=fragment.business_id if business_scope else order_id,
        tenant_id=fragment.tenant_id, business_id=fragment.business_id,
        truth_fragment=fragment, truth_payload=truth_payload,
        fragments=(*fragments, audit_fragment), extra_widgets=tuple(widgets),
    )


def _build_client_outcome_truth(handlers, *, order_id: str, lead_id: str) -> dict[str, Any] | None:
    return _build_economic_truth(handlers, order_id=order_id, lead_id=lead_id, business_scope=False)


def get_client_outcome_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_client_outcome_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return EconomicTruthResponse(found=True, **read_model)

def export_client_outcome_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    read_model = handlers._build_client_outcome_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicExportResponse(found=False)
    return export_read_model(EconomicTruthResponse(found=True, **read_model), 'client_outcome', order_id)

def get_client_outcome_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_client_outcome_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return project_summary_widgets(read_model, 'client_outcome_audit', order_id, 'audit_provenance')

def get_client_outcome_anomalies(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers._build_client_outcome_truth(order_id=order_id, lead_id=lead_id)
    if read_model is None:
        return EconomicTruthResponse(found=False)
    return project_summary_widgets(read_model, 'client_outcome_anomalies', order_id, 'anomaly')
