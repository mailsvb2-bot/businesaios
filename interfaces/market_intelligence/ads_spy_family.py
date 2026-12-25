from interfaces.market_intelligence.base import market_family_connector_type

AdsSpyFamilyConnector = market_family_connector_type("AdsSpyFamilyConnector", "ads_spy", module=__name__)

__all__ = ["AdsSpyFamilyConnector"]
