"""Read-only adapter over canonical booking, sales and state projections."""
from __future__ import annotations

import math
import time

from application.business_flows import bookings, sales
from application.business_flows.projection import flow_payloads
from contracts.supply import BusinessLiveState


def _verified_score(snapshot, field, now_ms):
    record = snapshot.fields.get(field) if snapshot is not None else None
    if record is None or record.conflict or not record.evidence_refs or not record.authoritative:
        return None
    if record.value_kind != 'known' or record.freshness_status != 'fresh':
        return None
    ttl = record.meta.get('effective_ttl_ms')
    if type(ttl) is not int or ttl < 0 or not 0 <= now_ms - record.observed_at_ms <= ttl:
        return None
    if record.valid_from_ms is not None and now_ms < record.valid_from_ms:
        return None
    if record.valid_until_ms is not None and now_ms > record.valid_until_ms:
        return None
    if record.superseded_at_ms is not None and now_ms >= record.superseded_at_ms:
        return None
    value = record.value
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        return None
    return float(value)


def read_live_state(*, event_store, snapshot_store, tenant_id, business_id, now_ms=None):
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    scope = dict(tenant_id=tenant_id, business_id=business_id)
    snapshot = snapshot_store.load_latest(**scope)
    if snapshot is not None and (snapshot.tenant_id != tenant_id or snapshot.business_id != business_id):
        raise ValueError('canonical supply snapshot scope mismatch')
    slots = bookings.upcoming(bookings.replay(flow_payloads(event_store, event_type='bookings@v1', **scope)), now_ms=now)
    available = sum(slot.status == 'open' for slot in slots)
    booked = sum(slot.status == 'booked' for slot in slots)
    leads = sales.replay(flow_payloads(event_store, event_type='sales_pipeline@v1', **scope)).leads.values()
    won = sum(lead.stage == sales.Stage.WON for lead in leads)
    lost = sum(lead.stage == sales.Stage.LOST for lead in leads)
    scores = {name: _verified_score(snapshot, 'supply.' + name, now) for name in
              ('response_speed_score', 'quality_score', 'risk_score', 'reputation_score', 'margin_score')}
    missing = tuple(name for name, value in scores.items() if value is None)
    capacity = available / (available + booked) if available + booked else 0.0
    return BusinessLiveState(
        business_id=business_id, open_now=False,
        capacity_score=capacity, queue_load=booked / (available + booked) if available + booked else 0.0,
        conversion_score=won / (won + lost) if won + lost else 0.0,
        response_speed_score=scores['response_speed_score'] or 0.0,
        quality_score=scores['quality_score'] or 0.0,
        risk_score=1.0 if missing else scores['risk_score'],
        reputation_score=scores['reputation_score'] or 0.0,
        margin_score=scores['margin_score'] or 0.0,
        features={'available_slots': available, 'booked_slots': booked, 'closed_sales': won + lost,
                  'missing_metrics': len(missing)},
    )
