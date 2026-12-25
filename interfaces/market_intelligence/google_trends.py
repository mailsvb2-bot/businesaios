from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.search_intelligence_family import SearchIntelligenceFamilyConnector

GoogleTrendsConnector = market_connector_type("GoogleTrendsConnector", "google_trends", SearchIntelligenceFamilyConnector, module=__name__, provider_key="google")

__all__ = ["GoogleTrendsConnector"]
