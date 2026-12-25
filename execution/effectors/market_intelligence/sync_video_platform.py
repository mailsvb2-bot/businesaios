from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.vimeo import VimeoConnector

SyncVideoPlatformEffector = market_effector_type("SyncVideoPlatformEffector", "sync_video_platform", VimeoConnector, module=__name__)

__all__ = ["SyncVideoPlatformEffector"]
