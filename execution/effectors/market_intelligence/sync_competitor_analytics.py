from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.similarweb import SimilarwebConnector

SyncCompetitorAnalyticsEffector = market_effector_type("SyncCompetitorAnalyticsEffector", "sync_competitor_analytics", SimilarwebConnector, module=__name__)

__all__ = ["SyncCompetitorAnalyticsEffector"]
