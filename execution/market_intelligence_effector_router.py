from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from contracts.platforms.market_intelligence_provider_catalog import FAMILY_OPERATIONS
from contracts.platforms.market_intelligence_provider_catalog import (
    MARKET_INTELLIGENCE_ACTION_TO_FAMILY as _ACTION_TO_FAMILY,
)
from execution.effectors.market_intelligence._base import MarketIntelEffectorBase
from execution.market_intelligence_connector_resolver import MarketIntelligenceConnectorResolver

CANON_MARKET_INTELLIGENCE_EFFECTOR_ROUTER = True


_ACTION_TO_OPERATION = {action: FAMILY_OPERATIONS[family][0] for action, family in _ACTION_TO_FAMILY.items()}

@dataclass
class MarketIntelligenceProviderRoutedEffector(MarketIntelEffectorBase):
    action_type: str = 'sync_marketplace_catalog'
    external_system: str = 'market_intelligence'
    connector: object | None = None
    operation: str = 'sync_catalog'
    source_family: str = 'marketplace'
    connector_resolver: MarketIntelligenceConnectorResolver = field(default_factory=MarketIntelligenceConnectorResolver)

    def __post_init__(self) -> None:
        return None

    def execute(self, action: Mapping[str, object]):
        payload = dict(action.get('payload') or {}) if isinstance(action.get('payload'), Mapping) else {}
        provider = str(payload.get('provider') or '').strip()
        if not provider:
            raise ValueError('market intelligence provider is required in action.payload.provider')
        self.connector = self.connector_resolver.build(provider)
        self.source_family = _ACTION_TO_FAMILY[self.action_type]
        self.operation = _ACTION_TO_OPERATION[self.action_type]
        return super().execute(action)


@dataclass(frozen=True)
class MarketIntelligenceEffectorRouter:
    def build(self, *, action_type: str):
        normalized = str(action_type or '').strip()
        if normalized not in _ACTION_TO_OPERATION:
            raise KeyError(f'unknown market intelligence action_type: {normalized}')
        return MarketIntelligenceProviderRoutedEffector(
            action_type=normalized,
            operation=_ACTION_TO_OPERATION[normalized],
            source_family=_ACTION_TO_FAMILY[normalized],
        )


__all__ = [
    'CANON_MARKET_INTELLIGENCE_EFFECTOR_ROUTER',
    'MarketIntelligenceEffectorRouter',
    'MarketIntelligenceProviderRoutedEffector',
]
