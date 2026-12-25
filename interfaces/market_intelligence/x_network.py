from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.professional_network_family import ProfessionalNetworkFamilyConnector

XNetworkConnector = market_connector_type("XNetworkConnector", "x_network", ProfessionalNetworkFamilyConnector, module=__name__, provider_key="x")

__all__ = ["XNetworkConnector"]
