"""Website interfaces; SiteConnector is currently a placeholder."""

from .registry import CONNECTORS
from .site_connector import SiteConnector

__all__ = ["SiteConnector", "CONNECTORS"]
