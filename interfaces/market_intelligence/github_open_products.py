from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector

GithubOpenProductsConnector = market_connector_type("GithubOpenProductsConnector", "github_open_products", ContentPlatformFamilyConnector, module=__name__)

__all__ = ["GithubOpenProductsConnector"]
