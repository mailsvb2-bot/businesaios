from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.review_platform_family import ReviewPlatformFamilyConnector

TrustpilotConnector = market_connector_type("TrustpilotConnector", "trustpilot", ReviewPlatformFamilyConnector, module=__name__)

__all__ = ["TrustpilotConnector"]
