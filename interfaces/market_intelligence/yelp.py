from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.review_platform_family import ReviewPlatformFamilyConnector

YelpConnector = market_connector_type("YelpConnector", "yelp", ReviewPlatformFamilyConnector, module=__name__)

__all__ = ["YelpConnector"]
