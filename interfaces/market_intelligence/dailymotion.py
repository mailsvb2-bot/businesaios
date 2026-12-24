from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.video_platform_family import VideoPlatformFamilyConnector

DailymotionConnector = market_connector_type("DailymotionConnector", "dailymotion", VideoPlatformFamilyConnector, module=__name__)

__all__ = ["DailymotionConnector"]
