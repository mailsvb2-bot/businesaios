from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.medium import MediumConnector

SyncContentPublicationsEffector = market_effector_type("SyncContentPublicationsEffector", "sync_content_publications", MediumConnector, module=__name__)

__all__ = ["SyncContentPublicationsEffector"]
