from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

WoocommerceStoreConnector = market_connector_type("WoocommerceStoreConnector", "woocommerce_store", MarketplaceFamilyConnector, module=__name__, provider_key="woocommerce")

__all__ = ["WoocommerceStoreConnector"]
