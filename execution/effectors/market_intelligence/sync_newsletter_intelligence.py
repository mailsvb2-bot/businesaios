from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.beehiiv import BeehiivConnector

SyncNewsletterIntelligenceEffector = market_effector_type("SyncNewsletterIntelligenceEffector", "sync_newsletter_intelligence", BeehiivConnector, module=__name__)

__all__ = ["SyncNewsletterIntelligenceEffector"]
