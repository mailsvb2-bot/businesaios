from interfaces.market_intelligence.ads_library_family import AdsLibraryFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

GoogleAdsPreviewConnector = market_connector_type("GoogleAdsPreviewConnector", "google_ads_preview", AdsLibraryFamilyConnector, module=__name__, provider_key="google")

__all__ = ["GoogleAdsPreviewConnector"]
