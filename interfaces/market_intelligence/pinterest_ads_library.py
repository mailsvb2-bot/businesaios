from interfaces.market_intelligence.ads_library_family import AdsLibraryFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

PinterestAdsLibraryConnector = market_connector_type("PinterestAdsLibraryConnector", "pinterest_ads_library", AdsLibraryFamilyConnector, module=__name__, provider_key="pinterest")

__all__ = ["PinterestAdsLibraryConnector"]
