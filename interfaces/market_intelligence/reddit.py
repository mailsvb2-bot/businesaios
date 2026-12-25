from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.professional_network_family import ProfessionalNetworkFamilyConnector

RedditConnector = market_connector_type("RedditConnector", "reddit", ProfessionalNetworkFamilyConnector, module=__name__)

__all__ = ["RedditConnector"]
