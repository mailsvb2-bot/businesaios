from interfaces.market_intelligence.ads_spy_family import AdsSpyFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

PoweradspyConnector = market_connector_type("PoweradspyConnector", "poweradspy", AdsSpyFamilyConnector, module=__name__)

__all__ = ["PoweradspyConnector"]
