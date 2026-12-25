from interfaces.market_intelligence.base import market_family_connector_type

AppStoreFamilyConnector = market_family_connector_type("AppStoreFamilyConnector", "app_store", module=__name__)

__all__ = ["AppStoreFamilyConnector"]
