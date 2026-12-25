from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.video_platform_family import VideoPlatformFamilyConnector

RumbleConnector = market_connector_type("RumbleConnector", "rumble", VideoPlatformFamilyConnector, module=__name__)

__all__ = ["RumbleConnector"]
