from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

WildberriesConnector = market_connector_type("WildberriesConnector", "wildberries", MarketplaceFamilyConnector, module=__name__)

__all__ = ["WildberriesConnector"]
