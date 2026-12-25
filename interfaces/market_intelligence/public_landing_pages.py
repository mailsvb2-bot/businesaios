from interfaces.market_intelligence.base import market_connector_type
from interfaces.market_intelligence.landing_intelligence_family import LandingIntelligenceFamilyConnector

PublicLandingPagesConnector = market_connector_type("PublicLandingPagesConnector", "public_landing_pages", LandingIntelligenceFamilyConnector, module=__name__, provider_key="web")

__all__ = ["PublicLandingPagesConnector"]
