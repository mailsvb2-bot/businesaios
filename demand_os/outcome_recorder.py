from __future__ import annotations

import time

from config.execution_contract import is_canonical_decision_path
from lead_outcomes import LeadOutcomeRegistry
from observability.demand import emit_outcome_events as emit_outcome_event
from routing_execution.delivery_status import persisted_delivery_status
from shared.numbers import coerce_float, coerce_int


class DemandOutcomeRecorder:
    def __init__(self, *, outcomes: LeadOutcomeRegistry, optimizer, event_log: object | None = None) -> None:
        self._outcomes = outcomes
        self._optimizer = optimizer
        self._event_log = event_log

    def seed(self, *, request, decision, delivery) -> None:
        trace = dict(getattr(decision, 'trace', {}) or {})
        trace_path = str(trace.get('decision_path') or '').strip()
        selected_business_id = str(getattr(decision, 'selected_business_id', '') or '').strip() or None
        if selected_business_id and (not trace_path or not is_canonical_decision_path(trace_path)):
            raise ValueError('outcome seed requires canonical decision trace for routed requests')
        delivery_status = persisted_delivery_status(
            getattr(delivery, 'delivery_status', None),
            delivery_missing=delivery is None,
        )
        delivered_at_ms = coerce_int(
            getattr(delivery, 'delivered_at_ms', 0) if delivery is not None else 0,
            0,
            minimum=0,
        )
        if delivery is not None and delivery_status == 'delivered' and delivered_at_ms <= 0:
            raise ValueError('delivered outcome requires a confirmed timestamp')
        if delivery_status != 'delivered':
            delivered_at_ms = 0
        seed_row = {
            'request_id': request.request_id,
            'customer_id': request.customer_id,
            'business_id': decision.selected_business_id,
            'requires_manual_review': bool(decision.requires_manual_review),
            'decision_trace': trace,
            'delivery_status': delivery_status,
            'channel': getattr(delivery, 'channel', ''),
            'created_at_ms': int(getattr(request, 'created_at_ms', 0) or 0),
            'delivered_at_ms': delivered_at_ms,
            'outcome_updated_at_ms': int(delivered_at_ms or getattr(request, 'created_at_ms', 0) or 0),
        }
        def transition(current):
            if current:
                if any(current.get(key) != seed_row.get(key) for key in ('request_id', 'customer_id', 'business_id')):
                    raise ValueError('outcome seed identity conflict')
                # A replay must not erase a verified delivery or a final outcome.
                return current
            return {**seed_row, 'status': delivery_status,
                    'timeline': [f'seed:{delivery_status}']}
        self._outcomes.mutate(request.request_id, transition)

    def record(self, *, request_id: str, converted: bool, revenue: float = 0.0, quality_issue: bool = False, refunded: bool = False, lost: bool = False) -> dict[str, object]:
        normalized_revenue = coerce_float(revenue, 0.0, minimum=0.0)
        if converted and lost:
            raise ValueError('outcome cannot be both converted and lost')
        if refunded and not converted and normalized_revenue <= 0.0:
            raise ValueError('refund requires a converted or revenue-bearing outcome')
        final_status = 'lost' if lost else ('converted' if converted else 'closed')

        def transition(current):
            if not current:
                raise KeyError(str(request_id))
            if bool(current.get('requires_manual_review')) or not current.get('business_id'):
                if converted or normalized_revenue > 0.0 or refunded or lost:
                    raise ValueError('cannot record routed outcome for manual review request')
            previous_ts = int(current.get('outcome_updated_at_ms') or current.get('delivered_at_ms') or current.get('created_at_ms') or 0)
            return {
                **current, 'converted': bool(converted), 'revenue': normalized_revenue,
                'status': final_status, 'quality_issue': bool(quality_issue),
                'refunded': bool(refunded), 'lost': bool(lost),
                'outcome_updated_at_ms': max(previous_ts + 1, int(time.time() * 1000)),
                'timeline': [*(current.get('timeline') or []), f'final:{final_status}'],
            }
        result = self._outcomes.mutate(request_id, transition)
        rows = tuple(self._outcomes.snapshot().values())
        policy_state = self._optimizer.learn(rows)
        emit_outcome_event(self._event_log, 'outcome_recorded', {'request_id': request_id, 'business_id': result.get('business_id', ''), 'converted': bool(converted), 'revenue': normalized_revenue})
        return {'outcome': result, 'policy_state': policy_state}
