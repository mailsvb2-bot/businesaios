from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.competitor_analytics_family import CompetitorAnalyticsFamilyConnector

SimilarwebConnector = market_connector_type("SimilarwebConnector", "similarweb", CompetitorAnalyticsFamilyConnector, module=__name__)

__all__ = ["SimilarwebConnector"]
