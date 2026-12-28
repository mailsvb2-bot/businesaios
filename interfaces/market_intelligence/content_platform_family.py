from interfaces.market_intelligence.base import market_connector_type, market_family_connector_type

ContentPlatformFamilyConnector = market_family_connector_type("ContentPlatformFamilyConnector", "content_platform", module=__name__)

TedPublicProcurementConnector = market_connector_type("TedPublicProcurementConnector", "ted_public_procurement", ContentPlatformFamilyConnector, module=__name__)

__all__ = ["ContentPlatformFamilyConnector", "TedPublicProcurementConnector"]
