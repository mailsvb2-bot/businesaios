from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from contracts.platforms.market_intelligence_contract import SOURCE_FAMILIES, normalize_source_family
from contracts.platforms.market_intelligence_provider_catalog import (
    MARKET_INTELLIGENCE_ACTION_TO_FAMILY as _ALLOWED_ACTIONS,
)
from contracts.platforms.market_intelligence_provider_catalog import (
    PROVIDER_CATALOG,
    public_market_profile,
)
from execution.market_intelligence_models import MarketIntelligenceIngestionRequest

CANON_MARKET_INTELLIGENCE_POLICY = True

_ALLOWED_PROVIDERS = {family: tuple(provider for provider, entry in PROVIDER_CATALOG.items() if entry.source_family == family)
                      for family in SOURCE_FAMILIES}


@dataclass(frozen=True)
class MarketIntelligencePolicy:
    max_limit: int = 100
    enabled_families: tuple[str, ...] = field(default_factory=lambda: tuple(SOURCE_FAMILIES))

    def validate_request(self, request: MarketIntelligenceIngestionRequest) -> MarketIntelligenceIngestionRequest:
        family = normalize_source_family(request.source_family)
        if family not in set(self.enabled_families):
            raise ValueError(f'source_family disabled by policy: {family}')
        expected_family = _ALLOWED_ACTIONS.get(str(request.action_type).strip())
        if expected_family != family:
            raise ValueError('action_type/source_family mismatch')
        if request.provider not in set(_ALLOWED_PROVIDERS.get(family, ())):
            raise ValueError(f'provider not allowed for family: {request.provider}')
        if request.limit > int(self.max_limit):
            raise ValueError(f'limit exceeds policy max_limit={self.max_limit}')
        return request

    def allowed_connector_id(self, request: MarketIntelligenceIngestionRequest) -> str:
        return str(request.provider).strip()

    def summarize_result(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        records = list(payload.get('records') or []) if isinstance(payload, Mapping) else []
        prices = [float(item.get('price')) for item in records if isinstance(item, Mapping) and item.get('price') is not None]
        ratings = [float(item.get('rating')) for item in records if isinstance(item, Mapping) and item.get('rating') is not None]
        observation: dict[str, Any] = {}
        profile = public_market_profile(payload.get('provider'))
        if profile:
            metadata = payload.get('metadata') if isinstance(payload.get('metadata'), Mapping) else {}
            pages = metadata.get('page_metadata') or []
            page = pages[0] if isinstance(pages, list) and pages and isinstance(pages[0], Mapping) else {}
            observation = {
                'evidence_kind': profile['evidence_kind'],
                'observation_replayed': metadata.get('observation_replayed') is True,
                'observed_at': page.get('observed_at'),
                'sample_limited': page.get('sample_limited'),
                profile['count_key']: page.get(profile['count_key']),
                'interpretation': profile['interpretation'],
            }
        return {
            **observation,
            'records_count': len(records),
            'avg_price': (sum(prices) / len(prices)) if prices else None,
            'avg_rating': (sum(ratings) / len(ratings)) if ratings else None,
            'providers_seen': sorted({str(item.get('provider') or '').strip() for item in records if isinstance(item, Mapping)}),
        }


__all__ = ['CANON_MARKET_INTELLIGENCE_POLICY', 'MarketIntelligencePolicy']
