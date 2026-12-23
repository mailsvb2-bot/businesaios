from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from connectors.platform.market_intelligence.registry_bundle import market_intelligence_connector_catalog

CANON_MARKET_INTELLIGENCE_CONNECTOR_RESOLVER = True


@dataclass(frozen=True)
class MarketIntelligenceConnectorResolver:
    factories: Mapping[str, Callable[[], object]] = field(default_factory=lambda: dict(market_intelligence_connector_catalog()))

    def build(self, provider: str) -> object:
        provider_key = str(provider or '').strip()
        factory = self.factories.get(provider_key)
        if factory is None:
            raise KeyError(f'unknown market_intelligence provider: {provider_key}')
        return factory()


__all__ = ['CANON_MARKET_INTELLIGENCE_CONNECTOR_RESOLVER', 'MarketIntelligenceConnectorResolver']
