from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.review_platform_family import ReviewPlatformFamilyConnector

G2Connector = market_connector_type("G2Connector", "g2", ReviewPlatformFamilyConnector, module=__name__)

__all__ = ["G2Connector"]
