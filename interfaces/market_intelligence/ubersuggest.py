from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.competitor_analytics_family import CompetitorAnalyticsFamilyConnector

UbersuggestConnector = market_connector_type("UbersuggestConnector", "ubersuggest", CompetitorAnalyticsFamilyConnector, module=__name__)

__all__ = ["UbersuggestConnector"]
