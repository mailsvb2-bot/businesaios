from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.professional_network_family import ProfessionalNetworkFamilyConnector

QuoraConnector = market_connector_type("QuoraConnector", "quora", ProfessionalNetworkFamilyConnector, module=__name__)

__all__ = ["QuoraConnector"]
