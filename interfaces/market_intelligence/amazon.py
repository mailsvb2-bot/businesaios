from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

AmazonConnector = market_connector_type("AmazonConnector", "amazon", MarketplaceFamilyConnector, module=__name__)

__all__ = ["AmazonConnector"]
