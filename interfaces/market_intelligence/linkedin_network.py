from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.professional_network_family import ProfessionalNetworkFamilyConnector

LinkedinNetworkConnector = market_connector_type("LinkedinNetworkConnector", "linkedin_network", ProfessionalNetworkFamilyConnector, module=__name__, provider_key="linkedin")

__all__ = ["LinkedinNetworkConnector"]
