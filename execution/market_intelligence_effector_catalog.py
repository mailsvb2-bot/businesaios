from __future__ import annotations

from contracts.platforms.market_intelligence_provider_catalog import MARKET_INTELLIGENCE_ACTION_TO_FAMILY
from execution.market_intelligence_effector_router import MarketIntelligenceEffectorRouter

CANON_MARKET_INTELLIGENCE_EFFECTOR_CATALOG = True


MARKET_INTELLIGENCE_ACTION_TYPES = tuple(MARKET_INTELLIGENCE_ACTION_TO_FAMILY)

def build_market_intelligence_effector(*, action_type: str):
    return MarketIntelligenceEffectorRouter().build(action_type=action_type)


__all__ = ['CANON_MARKET_INTELLIGENCE_EFFECTOR_CATALOG', 'MARKET_INTELLIGENCE_ACTION_TYPES', 'build_market_intelligence_effector']
