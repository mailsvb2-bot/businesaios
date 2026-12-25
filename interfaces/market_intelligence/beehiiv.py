from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.newsletter_intelligence_family import NewsletterIntelligenceFamilyConnector

BeehiivConnector = market_connector_type("BeehiivConnector", "beehiiv", NewsletterIntelligenceFamilyConnector, module=__name__)

__all__ = ["BeehiivConnector"]
