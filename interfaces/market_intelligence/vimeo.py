from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.video_platform_family import VideoPlatformFamilyConnector

VimeoConnector = market_connector_type("VimeoConnector", "vimeo", VideoPlatformFamilyConnector, module=__name__)

__all__ = ["VimeoConnector"]
