"""Boot projection of the canonical market-intelligence connector registry."""
from connectors.platform.market_intelligence.registry_bundle import (
    market_intelligence_connector_catalog as load_market_intelligence_connector_catalog,
)

CANON_MARKET_INTELLIGENCE_BOOT = True

__all__ = ['CANON_MARKET_INTELLIGENCE_BOOT', 'load_market_intelligence_connector_catalog']
