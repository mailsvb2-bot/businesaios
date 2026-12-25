from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.public_landing_pages import PublicLandingPagesConnector

CrawlCompetitorLandingEffector = market_effector_type("CrawlCompetitorLandingEffector", "crawl_competitor_landing", PublicLandingPagesConnector, module=__name__)

__all__ = ["CrawlCompetitorLandingEffector"]
