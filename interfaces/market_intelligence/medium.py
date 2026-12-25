from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector

MediumConnector = market_connector_type("MediumConnector", "medium", ContentPlatformFamilyConnector, module=__name__)

__all__ = ["MediumConnector"]
