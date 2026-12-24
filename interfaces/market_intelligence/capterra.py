from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.review_platform_family import ReviewPlatformFamilyConnector

CapterraConnector = market_connector_type("CapterraConnector", "capterra", ReviewPlatformFamilyConnector, module=__name__)

__all__ = ["CapterraConnector"]
