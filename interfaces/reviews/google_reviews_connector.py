from __future__ import annotations

from interfaces.common.base_connector import BaseConnector
from interfaces.common.connector_capabilities import ConnectorCapabilities
from interfaces.common.connector_maturity import ConnectorMaturity


class GoogleReviewsConnector(BaseConnector):
    connector_name = "google_reviews_connector"

    def connector_maturity(self) -> ConnectorMaturity:
        return ConnectorMaturity.PLACEHOLDER

    def connector_capabilities(self) -> ConnectorCapabilities:
        return ConnectorCapabilities.placeholder(maturity=self.connector_maturity().value)
