from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

EtsyConnector = market_connector_type("EtsyConnector", "etsy", MarketplaceFamilyConnector, module=__name__)

__all__ = ["EtsyConnector"]
