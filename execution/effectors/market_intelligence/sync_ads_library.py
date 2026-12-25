from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.facebook_ad_library import FacebookAdLibraryConnector

SyncAdsLibraryEffector = market_effector_type("SyncAdsLibraryEffector", "sync_ads_library", FacebookAdLibraryConnector, module=__name__)

__all__ = ["SyncAdsLibraryEffector"]
