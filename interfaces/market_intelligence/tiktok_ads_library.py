from interfaces.market_intelligence.ads_library_family import AdsLibraryFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

TiktokAdsLibraryConnector = market_connector_type("TiktokAdsLibraryConnector", "tiktok_ads_library", AdsLibraryFamilyConnector, module=__name__, provider_key="tiktok")

__all__ = ["TiktokAdsLibraryConnector"]
