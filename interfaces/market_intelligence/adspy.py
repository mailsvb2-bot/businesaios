from interfaces.market_intelligence.ads_spy_family import AdsSpyFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

AdspyConnector = market_connector_type("AdspyConnector", "adspy", AdsSpyFamilyConnector, module=__name__)

__all__ = ["AdspyConnector"]
