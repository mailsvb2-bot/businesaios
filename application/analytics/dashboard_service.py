from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from application.analytics.business_analytics_service import ApplicationBusinessAnalyticsService
from core.analytics.analytics_dashboard import AnalyticsDashboardService
from core.analytics.analytics_explainability_trace import AnalyticsExplainabilityService
from core.analytics.analytics_rollup import AnalyticsRollupService


def _media_delivery(events, *, tenant_id: str, start_ms: int, end_ms: int) -> dict[str, Any]:
    """Count recorded audio outcomes, not unique deliveries or provider receipts."""
    counts = dict.fromkeys(('delivered', 'accepted', 'failed', 'unknown'), 0)
    by_channel: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for event in events:
        ts, payload = event.get('timestamp_ms'), event.get('payload')
        if (event.get('tenant_id') != tenant_id or event.get('event_type') != 'audio_sent'
                or type(ts) is not int or not start_ms <= ts <= end_ms or not isinstance(payload, dict)):
            continue
        meta = payload.get('meta')
        meta = meta if isinstance(meta, dict) else {}
        if meta.get('dedup') is True:
            continue
        channel = payload.get('channel') or meta.get('channel')
        channel = channel if channel in ('telegram', 'vk', 'max') else 'unknown'
        kind = payload.get('kind')
        kind = kind if kind in ('voice', 'audio') else 'unknown'
        by_channel[channel] = by_channel.get(channel, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        if payload.get('ok') is False:
            state = 'failed'
        elif payload.get('ok') is not True:
            state = 'unknown'
        elif meta.get('delivery_finalized') is True and meta.get('mode') not in ('queued', 'accepted', 'noop'):
            state = 'delivered'
        elif meta.get('delivery_phase') == 'accepted_for_delivery' or meta.get('mode') in ('queued', 'accepted'):
            state = 'accepted'
        else:
            state = 'unknown'
        counts[state] += 1
    return {'tenant_id': tenant_id, 'generated_at_ms': end_ms,
            'window_days': (end_ms - start_ms) // 86400000,
            'total': sum(counts.values()), **counts, 'by_channel': by_channel, 'by_kind': by_kind,
            'measurement': 'recorded_audio_outcomes'}


@dataclass
class ApplicationAnalyticsDashboardService:
    event_store: Any
    _business: ApplicationBusinessAnalyticsService = field(init=False)
    _dashboard: AnalyticsDashboardService = field(default_factory=AnalyticsDashboardService)
    _explain: AnalyticsExplainabilityService = field(default_factory=AnalyticsExplainabilityService)
    _rollup: AnalyticsRollupService = field(default_factory=AnalyticsRollupService)

    def __post_init__(self) -> None:
        object.__setattr__(self, '_business', ApplicationBusinessAnalyticsService(event_store=self.event_store))

    def build_dashboard_bundle(self, *, tenant_id: str, window_days: int = 30) -> dict[str, Any]:
        business = self._business.build_scorecard(tenant_id=str(tenant_id), window_days=int(window_days))
        dashboard = self._dashboard.build_dashboard(tenant_id=str(tenant_id), window_days=int(window_days), business_scorecard=business)
        explainability = self._explain.build_from_business_scorecard(scorecard=business)
        tenant_rollup = self._rollup.build_tenant_rollup(dashboard=dashboard, business_scorecard=business)
        end_ms = business.generated_at_ms
        start_ms = max(0, end_ms - business.window_days * 86400000)
        media = _media_delivery(self.event_store.iter_events(
            tenant_id=business.tenant_id, start_ms=start_ms, end_ms=end_ms, event_type='audio_sent',
        ), tenant_id=business.tenant_id, start_ms=start_ms, end_ms=end_ms)
        media['window_days'] = business.window_days
        return {
            'media_delivery': media,
            'dashboard': asdict(dashboard),
            'explainability': asdict(explainability),
            'tenant_rollup': asdict(tenant_rollup),
            'business': asdict(business),
        }
