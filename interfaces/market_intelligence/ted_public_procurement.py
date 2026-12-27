from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector

TedPublicProcurementConnector = market_connector_type("TedPublicProcurementConnector", "ted_public_procurement", ContentPlatformFamilyConnector, module=__name__)

__all__ = ["TedPublicProcurementConnector"]
