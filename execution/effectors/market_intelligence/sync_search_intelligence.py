from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.google_search import GoogleSearchConnector

SyncSearchIntelligenceEffector = market_effector_type("SyncSearchIntelligenceEffector", "sync_search_intelligence", GoogleSearchConnector, module=__name__)

__all__ = ["SyncSearchIntelligenceEffector"]
