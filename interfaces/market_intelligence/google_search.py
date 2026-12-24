from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.search_intelligence_family import SearchIntelligenceFamilyConnector

GoogleSearchConnector = market_connector_type("GoogleSearchConnector", "google_search", SearchIntelligenceFamilyConnector, module=__name__, provider_key="google")

__all__ = ["GoogleSearchConnector"]
