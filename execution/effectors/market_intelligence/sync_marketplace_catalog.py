from execution.effectors.market_intelligence._base import market_effector_type
from interfaces.market_intelligence.amazon import AmazonConnector

SyncMarketplaceCatalogEffector = market_effector_type("SyncMarketplaceCatalogEffector", "sync_marketplace_catalog", AmazonConnector, module=__name__)

__all__ = ["SyncMarketplaceCatalogEffector"]
