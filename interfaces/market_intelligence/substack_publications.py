from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector

SubstackPublicationsConnector = market_connector_type("SubstackPublicationsConnector", "substack_publications", ContentPlatformFamilyConnector, module=__name__, provider_key="substack")

__all__ = ["SubstackPublicationsConnector"]
