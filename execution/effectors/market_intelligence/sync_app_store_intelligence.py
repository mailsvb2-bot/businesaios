from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.google_play import GooglePlayConnector

SyncAppStoreIntelligenceEffector = market_effector_type("SyncAppStoreIntelligenceEffector", "sync_app_store_intelligence", GooglePlayConnector, module=__name__)

__all__ = ["SyncAppStoreIntelligenceEffector"]
