"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from click_economics.public_api import (
    build_click_billing_handoff_payload_from_client_outcome,
)
from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from entrypoints.api.economic_routes.payloads import audit_read_model, export_read_model
from runtime.economic_core import (
    build_click_economics_truth_fragment,
    build_click_economics_truth_snapshot_from_client_outcome,
)


def get_click_economics_truth(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    truth, _recon, _order, lifecycle, _corrected = payloads
    click_truth = build_click_economics_truth_snapshot_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    click_fragment = build_click_economics_truth_fragment(click_snapshot=click_truth)
    read_model = handlers.admin_read_service.build_read_model(
        scope_type='click_economics',
        scope_id=order_id,
        tenant_id=click_fragment.tenant_id,
        business_id=click_fragment.business_id,
        truth_payload={'click_economics': click_truth},
        truth_fragment=click_fragment,
        fragments=(),
        extra_widgets=(
            {'widget_id': 'economic_click_widget', 'kind': 'economic_click', 'payload': click_truth},
            {'widget_id': 'economic_click_billable_widget', 'kind': 'economic_click_billable', 'payload': click_truth.get('click_billable_fact')},
            {'widget_id': 'economic_click_handoff_widget', 'kind': 'economic_click_handoff', 'payload': build_click_billing_handoff_payload_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)},
        ),
    )
    return EconomicTruthResponse(found=True, **read_model)


def export_click_economics_truth(handlers, *, order_id: str, lead_id: str) -> EconomicExportResponse:
    return export_read_model(handlers.get_click_economics_truth(order_id=order_id, lead_id=lead_id), 'click_economics', order_id)


def get_click_economics_audit(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    read_model = handlers.get_click_economics_truth(order_id=order_id, lead_id=lead_id)
    if not read_model.found:
        return EconomicTruthResponse(found=False)
    return audit_read_model(read_model, 'click_economics_audit', order_id, {
        'domains_with_evidence': ('click_economics',),
        'billable_fact_ready': bool(((read_model.truth or {}).get('click_economics') or {}).get('click_billable_fact_ready')),
    })


def get_click_economics_handoff(handlers, *, order_id: str, lead_id: str) -> EconomicTruthResponse:
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    truth, _recon, _order, lifecycle, _corrected = payloads
    handoff = build_click_billing_handoff_payload_from_client_outcome(truth_snapshot=truth, lifecycle=lifecycle)
    return EconomicTruthResponse(
        found=True,
        scope_type='click_economics_handoff',
        scope_id=order_id,
        tenant_id=str(handoff.get('tenant_id') or ''),
        business_id=str(handoff.get('business_id') or ''),
        truth={'click_handoff': handoff},
        snapshot={'scope_type': 'click_economics_handoff', 'scope_id': order_id, 'domains': ('click_economics',), 'ready_for_export': bool(handoff.get('ready_for_export'))},
        widgets=({'widget_id': 'economic_click_handoff_widget', 'kind': 'economic_click_handoff', 'payload': handoff},),
    )
