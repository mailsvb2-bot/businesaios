from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.newsletter_intelligence_family import NewsletterIntelligenceFamilyConnector

SubstackNewslettersConnector = market_connector_type("SubstackNewslettersConnector", "substack_newsletters", NewsletterIntelligenceFamilyConnector, module=__name__, provider_key="substack")

__all__ = ["SubstackNewslettersConnector"]
