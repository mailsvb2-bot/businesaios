"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from typing import Any

from entrypoints.api.economic_models import EconomicExportResponse, EconomicTruthResponse
from runtime.economic_core import (
    build_client_outcome_truth_snapshot,
)
from runtime.export.client_outcome_export import (
    export_client_outcome_truth_snapshot,
    verify_client_outcome_truth_export,
)


def _build_client_outcome_payloads(handlers, *, order_id: str, lead_id: str) -> tuple[dict[str, Any], dict[str, Any], object, object, object] | None:
    co = handlers.client_outcome_handlers
    order = co.selection_service.get_order(order_id)
    lifecycle = co.lifecycle_service.get_state(order_id=order_id, lead_id=lead_id)
    commercial_state = co.commercial_state_service.get_state(order_id=order_id, lead_id=lead_id)
    corrected_economics = co.corrected_economics_service.get_state(order_id=order_id, lead_id=lead_id)
    reconciliation = co.reconciliation_service.reconcile(order_id=order_id, lead_id=lead_id)
    if order is None and lifecycle is None and commercial_state is None and corrected_economics is None and not reconciliation.found:
        return None
    reconciliation_payload = None if not reconciliation.found else {
        'found': reconciliation.found,
        'order_id': reconciliation.order_id,
        'lead_id': reconciliation.lead_id,
        'consistent': reconciliation.consistent,
        'issues': tuple(reconciliation.issues),
        'commercial_status': reconciliation.commercial_status,
        'economics_status': reconciliation.economics_status,
        'reversal_amount': reconciliation.reversal_amount,
        'corrected_revenue': reconciliation.corrected_revenue,
        'tenant_id': getattr(order, 'tenant_id', ''),
        'business_id': getattr(order, 'business_id', ''),
    }
    truth = build_client_outcome_truth_snapshot(
        order=order,
        lifecycle=lifecycle,
        commercial_state=commercial_state,
        corrected_economics=corrected_economics,
        reconciliation=reconciliation_payload,
    )
    if isinstance(lifecycle, dict):
        lead_payload = dict(lifecycle.get('lead') or {})
        stages_payload = dict(lifecycle.get('stages') or {})
        captured_payload = dict(dict(stages_payload.get('lead_captured') or {}).get('payload') or {})
        source_channel = lead_payload.get('source_channel') or captured_payload.get('source_channel')
        tracking_token = lead_payload.get('tracking_token') or captured_payload.get('tracking_token')
        click_id = lead_payload.get('click_id') or captured_payload.get('click_id')
        session_id = lead_payload.get('session_id') or captured_payload.get('session_id')
        lead_metadata = dict(lead_payload.get('metadata') or {})
        captured_metadata = dict(captured_payload.get('metadata') or {})
        click_price_minor = lead_payload.get('click_price_minor') or lead_metadata.get('click_price_minor') or captured_payload.get('click_price_minor') or captured_metadata.get('click_price_minor')
        click_price = lead_payload.get('click_price') or lead_metadata.get('click_price') or captured_payload.get('click_price') or captured_metadata.get('click_price')
        currency = lead_payload.get('currency') or lead_metadata.get('currency') or captured_payload.get('currency') or captured_metadata.get('currency')
        if source_channel:
            truth['source_channel'] = str(source_channel)
        if tracking_token:
            truth['tracking_token'] = str(tracking_token)
        if click_id:
            truth['click_id'] = str(click_id)
        if session_id:
            truth['session_id'] = str(session_id)
        if click_price_minor not in (None, ''):
            truth['click_price_minor'] = int(click_price_minor)
        elif click_price not in (None, ''):
            truth['click_price'] = click_price
        if currency:
            truth['currency'] = str(currency)
    return truth, {} if reconciliation_payload is None else reconciliation_payload, order, lifecycle, corrected_economics


def project_record(handlers, builder, order_id: str, lead_id: str, scope: str, domains: tuple[str, ...], fields: tuple[str, ...], *, include_lifecycle: bool = False) -> EconomicTruthResponse:
    """Read the scoped owner once, then allowlist the projection's public fields."""
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    truth, _, _, lifecycle, _ = payloads
    record = builder(truth_snapshot=truth, **({"lifecycle": lifecycle} if include_lifecycle else {}))
    payload = {field: getattr(record, field) for field in fields}
    return EconomicTruthResponse(
        found=True, scope_type=scope, scope_id=order_id,
        tenant_id=record.tenant_id, business_id=record.business_id,
        truth={scope: payload},
        snapshot={'scope_type': scope, 'scope_id': order_id, 'domains': domains, 'ready_for_export': record.ready_for_export},
        widgets=({'widget_id': f'economic_{scope}_widget', 'kind': f'economic_{scope}', 'payload': payload},),
    )


def export_read_model(read_model: EconomicTruthResponse, scope: str, order_id: str) -> EconomicExportResponse:
    if not read_model.found:
        return EconomicExportResponse(found=False)
    exported = export_client_outcome_truth_snapshot(read_model.truth)
    return EconomicExportResponse(
        found=True, scope_type=scope, scope_id=order_id,
        algorithm=str(exported['algorithm']), hash=str(exported['hash']),
        verified=verify_client_outcome_truth_export(exported),
        export_ready=bool(read_model.snapshot.get('ready_for_export')), payload=exported,
    )


def audit_read_model(read_model: EconomicTruthResponse, scope: str, order_id: str, facts: dict[str, Any]) -> EconomicTruthResponse:
    exported = export_client_outcome_truth_snapshot(read_model.truth)
    audit_payload = {
        'algorithm': str(exported['algorithm']), 'hash': str(exported['hash']),
        'verified': verify_client_outcome_truth_export(exported), **facts,
    }
    return EconomicTruthResponse(
        found=True, scope_type=scope, scope_id=order_id,
        tenant_id=str(read_model.tenant_id), business_id=str(read_model.business_id),
        truth={'audit_provenance': audit_payload}, snapshot=read_model.snapshot, widgets=read_model.widgets,
    )

def project_summary_widgets(read_model: dict[str, Any], scope: str, scope_id: str, fact: str) -> EconomicTruthResponse:
    wanted = {f'economic_{fact}_widget', 'economic_export_readiness_widget'}
    widgets = tuple(item for item in tuple(read_model.get('widgets') or ()) if item.get('widget_id') in wanted)
    return EconomicTruthResponse(
        found=True, scope_type=scope, scope_id=scope_id,
        tenant_id=str(read_model.get('tenant_id') or ''), business_id=str(read_model.get('business_id') or ''),
        truth={name: next((item.get('payload') for item in widgets if item.get('widget_id') == f'economic_{name}_widget'), None)
               for name in (fact, 'export_readiness')},
        snapshot=read_model.get('snapshot'), widgets=widgets,
    )

def project_manifest(handlers, builder, order_id: str, lead_id: str, domain: str) -> EconomicTruthResponse:
    payloads = handlers._build_client_outcome_payloads(order_id=order_id, lead_id=lead_id)
    if payloads is None:
        return EconomicTruthResponse(found=False)
    manifest = builder(truth_snapshot=payloads[0])
    payload = manifest.get('payload') or {}
    scope = f'{domain}_manifest'
    return EconomicTruthResponse(
        found=True, scope_type=scope, scope_id=order_id,
        tenant_id=str(payload.get('tenant_id') or ''), business_id=str(payload.get('business_id') or ''),
        truth={scope: manifest},
        snapshot={'scope_type': scope, 'scope_id': order_id, 'domains': (domain,), 'ready_for_export': bool(payload.get('ready_for_export'))},
        widgets=({'widget_id': f'economic_{scope}_widget', 'kind': f'economic_{scope}', 'payload': manifest},),
    )
