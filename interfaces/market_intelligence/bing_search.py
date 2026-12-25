from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.search_intelligence_family import SearchIntelligenceFamilyConnector

BingSearchConnector = market_connector_type("BingSearchConnector", "bing_search", SearchIntelligenceFamilyConnector, module=__name__, provider_key="bing")

__all__ = ["BingSearchConnector"]
