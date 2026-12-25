from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.marketplace_family import MarketplaceFamilyConnector

OzonConnector = market_connector_type("OzonConnector", "ozon", MarketplaceFamilyConnector, module=__name__)

__all__ = ["OzonConnector"]
