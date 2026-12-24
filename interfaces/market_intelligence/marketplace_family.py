from interfaces.market_intelligence.base import market_family_connector_type

MarketplaceFamilyConnector = market_family_connector_type("MarketplaceFamilyConnector", "marketplace", module=__name__)

__all__ = ["MarketplaceFamilyConnector"]
