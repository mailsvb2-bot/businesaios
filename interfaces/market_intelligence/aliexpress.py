from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

AliexpressConnector = market_connector_type("AliexpressConnector", "aliexpress", MarketplaceFamilyConnector, module=__name__)

__all__ = ["AliexpressConnector"]
