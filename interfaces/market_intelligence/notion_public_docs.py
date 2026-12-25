from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector

NotionPublicDocsConnector = market_connector_type("NotionPublicDocsConnector", "notion_public_docs", ContentPlatformFamilyConnector, module=__name__, provider_key="notion")

__all__ = ["NotionPublicDocsConnector"]
