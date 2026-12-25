from __future__ import annotations

from dataclasses import dataclass

from interfaces.market_intelligence.content_platform_family import ContentPlatformFamilyConnector


@dataclass
class GithubOpenProductsConnector(ContentPlatformFamilyConnector):
    connector_name: str = 'github_open_products'
    connector_id: str = 'github_open_products'
    provider_key: str = 'github_open_products'
    version: str = 'v1'

    def _operation_names(self) -> tuple[str, ...]:
        return ('sync_publications', 'fetch_repos')


__all__ = ['GithubOpenProductsConnector']
