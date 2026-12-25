from __future__ import annotations

from core.behavior.integration.offer_runtime_bridge import merge_behavior_offer_constraints
from core.behavior.integration.pricing_runtime_bridge import merge_behavior_price_constraints


def test_merge_behavior_price_constraints_chooses_more_conservative_band() -> None:
    world_state = {"price_constraints": {"max_band": "standard"}}
    behavior_payload = {"price_constraints": {"max_band": "low", "mode": "safe"}}
    result = merge_behavior_price_constraints(world_state, behavior_payload)
    assert result["price_constraints"]["max_band"] == "low"
    assert result["price_constraints"]["mode"] == "safe"


def test_merge_behavior_offer_constraints_overlays_behavior() -> None:
    world_state = {"offer_constraints": {"aggressive_allowed": True}}
    behavior_payload = {"offer_constraints": {"aggressive_allowed": False}}
    result = merge_behavior_offer_constraints(world_state, behavior_payload)
    assert result["offer_constraints"]["aggressive_allowed"] is False

def test_scope_aggregates_preserve_ordered_source_evidence():
    from datetime import UTC, datetime, timedelta

    from core.behavior.builders.channel_spinor_builder import build_channel_spinor
    from core.behavior.builders.event_spinor_builder import build_event_spinor
    from core.behavior.builders.offer_spinor_builder import build_offer_spinor
    from core.behavior.builders.role_spinor_builder import build_role_spinor
    from core.behavior.builders.stage_spinor_builder import build_stage_spinor
    from core.behavior.builders.window_spinor_builder import build_window_spinor

    start = datetime(2026, 1, 1, tzinfo=UTC)
    finish = start + timedelta(seconds=5)
    sources = [
        build_event_spinor({'event_id': 'a', 'entity_id': 'u', 'timestamp': start}),
        build_event_spinor({'event_id': 'b', 'entity_id': 'u', 'timestamp': finish, 'event_type': 'payment_failed'}),
    ]
    outputs = [fn('u', 'context', sources) for fn in (build_channel_spinor, build_offer_spinor, build_role_spinor, build_stage_spinor)]
    outputs.append(build_window_spinor('u', 'context', start, finish, sources))
    for result in outputs:
        assert result.source_event_refs == ('a', 'b')
        assert result.operator_trace == ('message_open', 'payment_failed')
        assert (result.started_at, result.ended_at) == (start, finish)
        assert result.psi_re == outputs[0].psi_re and result.psi_im == outputs[0].psi_im
    assert {output.scope_type for output in outputs} == {'channel', 'offer', 'role', 'stage', 'window'}
    empty = build_offer_spinor('u', 'context', [])
    assert empty.started_at == empty.ended_at and empty.source_event_refs == ()
