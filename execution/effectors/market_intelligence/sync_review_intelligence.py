from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.trustpilot import TrustpilotConnector

SyncReviewIntelligenceEffector = market_effector_type("SyncReviewIntelligenceEffector", "sync_review_intelligence", TrustpilotConnector, module=__name__)

__all__ = ["SyncReviewIntelligenceEffector"]
