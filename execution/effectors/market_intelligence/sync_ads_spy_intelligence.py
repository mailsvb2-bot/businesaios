from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.adspy import AdspyConnector

SyncAdsSpyIntelligenceEffector = market_effector_type("SyncAdsSpyIntelligenceEffector", "sync_ads_spy_intelligence", AdspyConnector, module=__name__)

__all__ = ["SyncAdsSpyIntelligenceEffector"]
