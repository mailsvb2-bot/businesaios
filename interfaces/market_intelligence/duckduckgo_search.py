from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.search_intelligence_family import SearchIntelligenceFamilyConnector

DuckduckgoSearchConnector = market_connector_type("DuckduckgoSearchConnector", "duckduckgo_search", SearchIntelligenceFamilyConnector, module=__name__, provider_key="duckduckgo")

__all__ = ["DuckduckgoSearchConnector"]
