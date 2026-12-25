from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

EbayConnector = market_connector_type("EbayConnector", "ebay", MarketplaceFamilyConnector, module=__name__)

__all__ = ["EbayConnector"]
