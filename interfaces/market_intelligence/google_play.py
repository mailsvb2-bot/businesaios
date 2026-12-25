from interfaces.market_intelligence.app_store_family import AppStoreFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

GooglePlayConnector = market_connector_type("GooglePlayConnector", "google_play", AppStoreFamilyConnector, module=__name__, provider_key="google")

__all__ = ["GooglePlayConnector"]
