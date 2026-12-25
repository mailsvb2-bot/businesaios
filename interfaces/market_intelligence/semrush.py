from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.competitor_analytics_family import CompetitorAnalyticsFamilyConnector

SemrushConnector = market_connector_type("SemrushConnector", "semrush", CompetitorAnalyticsFamilyConnector, module=__name__)

__all__ = ["SemrushConnector"]
