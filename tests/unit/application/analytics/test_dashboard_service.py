from __future__ import annotations

from application.analytics.dashboard_service import ApplicationAnalyticsDashboardService


class _EventStore:
    def __init__(self, events):
        self._events = list(events)

    def iter_events(self, *, tenant_id, start_ms, end_ms=None, event_type=None):
        for item in self._events:
            if str(item.get('tenant_id') or 'default') != str(tenant_id):
                continue
            yield dict(item)


def test_dashboard_service_builds_bundle():
    service = ApplicationAnalyticsDashboardService(
        event_store=_EventStore([
            {'tenant_id': 'tenant-1', 'event_type': 'offer_shown', 'user_id': 'u1', 'timestamp_ms': 1, 'payload': {}},
            {'tenant_id': 'tenant-1', 'event_type': 'offer_clicked', 'user_id': 'u1', 'timestamp_ms': 2, 'payload': {}},
            {'tenant_id': 'tenant-1', 'event_type': 'purchase_success', 'user_id': 'u1', 'timestamp_ms': 3, 'payload': {'amount': 20.0}},
            {'tenant_id': 'tenant-1', 'event_type': 'decision_issued', 'user_id': 'u1', 'timestamp_ms': 4, 'payload': {}},
            {'tenant_id': 'tenant-1', 'event_type': 'decision_executed', 'user_id': 'u1', 'timestamp_ms': 5, 'payload': {}},
            {'tenant_id': 'tenant-1', 'event_type': 'latency_span', 'user_id': 'u1', 'timestamp_ms': 6, 'payload': {'duration_ms': 500}},
        ])
    )
    bundle = service.build_dashboard_bundle(tenant_id='tenant-1', window_days=30)
    assert 'dashboard' in bundle
    assert 'explainability' in bundle
    assert 'tenant_rollup' in bundle


def test_dashboard_media_outcomes_are_scoped_and_do_not_invent_delivery(monkeypatch):
    from entrypoints.api.analytics_route_handlers import AnalyticsRouteHandlers

    monkeypatch.setattr("application.analytics.business_analytics_service.time.time", lambda: 200000.0)
    def row(channel, ok, meta, *, tenant="tenant-1", ts=199999000, kind="voice"):
        return {"tenant_id": tenant, "event_type": "audio_sent", "timestamp_ms": ts,
                "payload": {"channel": channel, "kind": kind, "ok": ok, "meta": meta,
                            "path": "/private/audio.ogg"}}

    store = _EventStore([
        row("max", True, {"delivery_finalized": True}),
        row("vk", True, {"delivery_phase": "accepted_for_delivery"}),
        row("telegram", False, {}),
        row(None, True, {}),
        row("max", True, {"dedup": True, "delivery_finalized": True}),
        row("max", True, {"delivery_finalized": True}, tenant="other"),
        row("max", True, {"delivery_finalized": True}, ts=1),
        row("max", True, {"delivery_finalized": True}, ts=200001000),
    ])
    result = AnalyticsRouteHandlers(event_store=store).get_dashboard_bundle(tenant_id="tenant-1", window_days=1)
    media = result["payload"]["media_delivery"]
    assert media["total"] == 4
    assert [media[key] for key in ("delivered", "accepted", "failed", "unknown")] == [1, 1, 1, 1]
    assert media["by_channel"] == {"max": 1, "vk": 1, "telegram": 1, "unknown": 1}
    assert media["by_kind"] == {"voice": 4}
    assert "private" not in repr(media)
