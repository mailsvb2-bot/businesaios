from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

ShopifyStoreConnector = market_connector_type("ShopifyStoreConnector", "shopify_store", MarketplaceFamilyConnector, module=__name__, provider_key="shopify")

__all__ = ["ShopifyStoreConnector"]
