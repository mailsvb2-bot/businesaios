from types import SimpleNamespace

from supply_state.canonical_live_state import read_live_state


def test_canonical_supply_uses_scoped_facts_and_denies_unknown_scores(monkeypatch):
    from supply_state import canonical_live_state

    calls = []

    def facts(store, **kwargs):
        calls.append(kwargs)
        if kwargs["event_type"] == "bookings@v1":
            return [{"step": "slot_opened", "slot_id": "a", "starts_at_ms": 2000, "duration_min": 60}]
        return []

    monkeypatch.setattr(canonical_live_state, "flow_payloads", facts)
    state = read_live_state(event_store=object(),
                            snapshot_store=SimpleNamespace(load_latest=lambda **kwargs: None),
                            tenant_id="t", business_id="b", now_ms=1000)
    assert state.capacity_score == 1.0
    assert state.features["available_slots"] == 1
    assert state.risk_score == 1.0
    assert state.response_speed_score == 0.0
    assert all(row["tenant_id"] == "t" and row["business_id"] == "b" for row in calls)
