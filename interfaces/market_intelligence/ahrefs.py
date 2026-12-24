from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.competitor_analytics_family import CompetitorAnalyticsFamilyConnector

AhrefsConnector = market_connector_type("AhrefsConnector", "ahrefs", CompetitorAnalyticsFamilyConnector, module=__name__)

__all__ = ["AhrefsConnector"]
