from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.reddit import RedditConnector

SyncProfessionalDiscussionsEffector = market_effector_type("SyncProfessionalDiscussionsEffector", "sync_professional_discussions", RedditConnector, module=__name__)

__all__ = ["SyncProfessionalDiscussionsEffector"]
