from interfaces.market_intelligence.ads_spy_family import AdsSpyFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

BigspyConnector = market_connector_type("BigspyConnector", "bigspy", AdsSpyFamilyConnector, module=__name__)

__all__ = ["BigspyConnector"]
