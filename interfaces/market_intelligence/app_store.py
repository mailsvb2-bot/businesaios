from interfaces.market_intelligence.app_store_family import AppStoreFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

AppStoreConnector = market_connector_type("AppStoreConnector", "app_store", AppStoreFamilyConnector, module=__name__, provider_key="apple")

__all__ = ["AppStoreConnector"]
