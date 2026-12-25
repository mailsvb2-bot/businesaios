from interfaces.market_intelligence.base import market_family_connector_type

AdsLibraryFamilyConnector = market_family_connector_type("AdsLibraryFamilyConnector", "ads_library", module=__name__)

__all__ = ["AdsLibraryFamilyConnector"]
