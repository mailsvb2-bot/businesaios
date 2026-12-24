"""Extracted owner logic for EconomicRouteHandlers."""

from __future__ import annotations

from typing import Any

from runtime.economic_core import (
    build_client_outcome_truth_snapshot,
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
