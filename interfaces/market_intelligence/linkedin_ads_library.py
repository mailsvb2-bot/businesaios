from interfaces.market_intelligence.ads_library_family import AdsLibraryFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

LinkedinAdsLibraryConnector = market_connector_type("LinkedinAdsLibraryConnector", "linkedin_ads_library", AdsLibraryFamilyConnector, module=__name__, provider_key="linkedin")

__all__ = ["LinkedinAdsLibraryConnector"]
