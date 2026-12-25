from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.newsletter_intelligence_family import NewsletterIntelligenceFamilyConnector

ConvertkitPublicConnector = market_connector_type("ConvertkitPublicConnector", "convertkit_public", NewsletterIntelligenceFamilyConnector, module=__name__, provider_key="convertkit")

__all__ = ["ConvertkitPublicConnector"]
