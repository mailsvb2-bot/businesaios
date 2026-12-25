from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.newsletter_intelligence_family import NewsletterIntelligenceFamilyConnector

MailchimpPublicConnector = market_connector_type("MailchimpPublicConnector", "mailchimp_public", NewsletterIntelligenceFamilyConnector, module=__name__, provider_key="mailchimp")

__all__ = ["MailchimpPublicConnector"]
