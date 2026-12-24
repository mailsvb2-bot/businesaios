from interfaces.market_intelligence.ads_library_family import AdsLibraryFamilyConnector
from interfaces.market_intelligence.base import market_connector_type

FacebookAdLibraryConnector = market_connector_type("FacebookAdLibraryConnector", "facebook_ad_library", AdsLibraryFamilyConnector, module=__name__, provider_key="meta")

__all__ = ["FacebookAdLibraryConnector"]
