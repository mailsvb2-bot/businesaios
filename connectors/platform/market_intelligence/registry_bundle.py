"""Single connector identity, factory and metadata catalog for market intelligence."""
from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from connectors.platform.connector_contract import BaseConnectorPlatformAdapter
from connectors.platform.connector_registry import ConnectorRegistryEntry
from interfaces.market_intelligence.adspy import AdspyConnector
from interfaces.market_intelligence.ahrefs import AhrefsConnector
from interfaces.market_intelligence.aliexpress import AliexpressConnector
from interfaces.market_intelligence.amazon import AmazonConnector
from interfaces.market_intelligence.app_store import AppStoreConnector
from interfaces.market_intelligence.apple_app_store import AppleAppStoreConnector
from interfaces.market_intelligence.beehiiv import BeehiivConnector
from interfaces.market_intelligence.bigspy import BigspyConnector
from interfaces.market_intelligence.bing_search import BingSearchConnector
from interfaces.market_intelligence.capterra import CapterraConnector
from interfaces.market_intelligence.content_platform_family import TedPublicProcurementConnector
from interfaces.market_intelligence.convertkit_public import ConvertkitPublicConnector
from interfaces.market_intelligence.dailymotion import DailymotionConnector
from interfaces.market_intelligence.duckduckgo_search import DuckduckgoSearchConnector
from interfaces.market_intelligence.ebay import EbayConnector
from interfaces.market_intelligence.etsy import EtsyConnector
from interfaces.market_intelligence.facebook_ad_library import FacebookAdLibraryConnector
from interfaces.market_intelligence.g2 import G2Connector
from interfaces.market_intelligence.github_open_products import GithubOpenProductsConnector
from interfaces.market_intelligence.google_ads_preview import GoogleAdsPreviewConnector
from interfaces.market_intelligence.google_play import GooglePlayConnector
from interfaces.market_intelligence.google_search import GoogleSearchConnector
from interfaces.market_intelligence.google_trends import GoogleTrendsConnector
from interfaces.market_intelligence.linkedin_ads_library import LinkedinAdsLibraryConnector
from interfaces.market_intelligence.linkedin_network import LinkedinNetworkConnector
from interfaces.market_intelligence.mailchimp_public import MailchimpPublicConnector
from interfaces.market_intelligence.medium import MediumConnector
from interfaces.market_intelligence.notion_public_docs import NotionPublicDocsConnector
from interfaces.market_intelligence.ozon import OzonConnector
from interfaces.market_intelligence.pinterest_ads_library import PinterestAdsLibraryConnector
from interfaces.market_intelligence.poweradspy import PoweradspyConnector
from interfaces.market_intelligence.public_landing_pages import PublicLandingPagesConnector
from interfaces.market_intelligence.quora import QuoraConnector
from interfaces.market_intelligence.reddit import RedditConnector
from interfaces.market_intelligence.rumble import RumbleConnector
from interfaces.market_intelligence.semrush import SemrushConnector
from interfaces.market_intelligence.shopify_store import ShopifyStoreConnector
from interfaces.market_intelligence.similarweb import SimilarwebConnector
from interfaces.market_intelligence.substack_newsletters import SubstackNewslettersConnector
from interfaces.market_intelligence.substack_publications import SubstackPublicationsConnector
from interfaces.market_intelligence.tiktok_ads_library import TiktokAdsLibraryConnector
from interfaces.market_intelligence.trustpilot import TrustpilotConnector
from interfaces.market_intelligence.twitch import TwitchConnector
from interfaces.market_intelligence.ubersuggest import UbersuggestConnector
from interfaces.market_intelligence.vimeo import VimeoConnector
from interfaces.market_intelligence.wildberries import WildberriesConnector
from interfaces.market_intelligence.woocommerce_store import WoocommerceStoreConnector
from interfaces.market_intelligence.x_network import XNetworkConnector
from interfaces.market_intelligence.yelp import YelpConnector

CANON_MARKET_INTELLIGENCE_REGISTRY_BUNDLE = True


# connector ID, provider identity, priority, family, exact factory.
_CONNECTOR_SPECS = (
    ('amazon', 'amazon', 20, 'marketplace', AmazonConnector),
    ('ebay', 'ebay', 20, 'marketplace', EbayConnector),
    ('etsy', 'etsy', 20, 'marketplace', EtsyConnector),
    ('aliexpress', 'aliexpress', 20, 'marketplace', AliexpressConnector),
    ('wildberries', 'wildberries', 20, 'marketplace', WildberriesConnector),
    ('ozon', 'ozon', 20, 'marketplace', OzonConnector),
    ('shopify_store', 'shopify', 20, 'marketplace', ShopifyStoreConnector),
    ('woocommerce_store', 'woocommerce', 20, 'marketplace', WoocommerceStoreConnector),
    ('facebook_ad_library', 'meta', 20, 'ads_library', FacebookAdLibraryConnector),
    ('tiktok_ads_library', 'tiktok', 20, 'ads_library', TiktokAdsLibraryConnector),
    ('google_ads_preview', 'google', 20, 'ads_library', GoogleAdsPreviewConnector),
    ('linkedin_ads_library', 'linkedin', 20, 'ads_library', LinkedinAdsLibraryConnector),
    ('pinterest_ads_library', 'pinterest', 20, 'ads_library', PinterestAdsLibraryConnector),
    ('similarweb', 'similarweb', 30, 'competitor_analytics', SimilarwebConnector),
    ('ahrefs', 'ahrefs', 30, 'competitor_analytics', AhrefsConnector),
    ('semrush', 'semrush', 30, 'competitor_analytics', SemrushConnector),
    ('ubersuggest', 'ubersuggest', 30, 'competitor_analytics', UbersuggestConnector),
    ('google_search', 'google', 20, 'search_intelligence', GoogleSearchConnector),
    ('bing_search', 'bing', 20, 'search_intelligence', BingSearchConnector),
    ('duckduckgo_search', 'duckduckgo', 20, 'search_intelligence', DuckduckgoSearchConnector),
    ('google_trends', 'google', 20, 'search_intelligence', GoogleTrendsConnector),
    ('linkedin_network', 'linkedin', 30, 'professional_network', LinkedinNetworkConnector),
    ('x_network', 'x', 30, 'professional_network', XNetworkConnector),
    ('reddit', 'reddit', 30, 'professional_network', RedditConnector),
    ('quora', 'quora', 30, 'professional_network', QuoraConnector),
    ('medium', 'medium', 30, 'content_platform', MediumConnector),
    ('substack_publications', 'substack', 30, 'content_platform', SubstackPublicationsConnector),
    ('notion_public_docs', 'notion', 30, 'content_platform', NotionPublicDocsConnector),
    ('github_open_products', 'github', 30, 'content_platform', GithubOpenProductsConnector),
    ('ted_public_procurement', 'ted_public_procurement', 30, 'content_platform', TedPublicProcurementConnector),
    ('google_play', 'google', 20, 'app_store', GooglePlayConnector),
    ('app_store', 'apple', 20, 'app_store', AppStoreConnector),
    ('apple_app_store', 'apple_app_store', 20, 'app_store', AppleAppStoreConnector),
    ('trustpilot', 'trustpilot', 20, 'review_platform', TrustpilotConnector),
    ('g2', 'g2', 20, 'review_platform', G2Connector),
    ('capterra', 'capterra', 20, 'review_platform', CapterraConnector),
    ('yelp', 'yelp', 20, 'review_platform', YelpConnector),
    ('public_landing_pages', 'web', 30, 'landing_intelligence', PublicLandingPagesConnector),
    ('vimeo', 'vimeo', 20, 'video_platform', VimeoConnector),
    ('rumble', 'rumble', 20, 'video_platform', RumbleConnector),
    ('dailymotion', 'dailymotion', 20, 'video_platform', DailymotionConnector),
    ('twitch', 'twitch', 20, 'video_platform', TwitchConnector),
    ('adspy', 'adspy', 30, 'ads_spy', AdspyConnector),
    ('bigspy', 'bigspy', 30, 'ads_spy', BigspyConnector),
    ('poweradspy', 'poweradspy', 30, 'ads_spy', PoweradspyConnector),
    ('substack_newsletters', 'substack', 30, 'newsletter_intelligence', SubstackNewslettersConnector),
    ('beehiiv', 'beehiiv', 30, 'newsletter_intelligence', BeehiivConnector),
    ('convertkit_public', 'convertkit', 30, 'newsletter_intelligence', ConvertkitPublicConnector),
    ('mailchimp_public', 'mailchimp', 30, 'newsletter_intelligence', MailchimpPublicConnector),
)

_CONNECTOR_CATALOG = MappingProxyType({cid: factory for cid, _, _, _, factory in _CONNECTOR_SPECS})


def market_intelligence_connector_catalog() -> Mapping[str, type[object]]:
    return _CONNECTOR_CATALOG


def build_market_intelligence_registry_entries() -> tuple[ConnectorRegistryEntry, ...]:
    return tuple(
        ConnectorRegistryEntry(
            connector_id=cid, provider=provider, version="v1",
            connector=BaseConnectorPlatformAdapter(connector_id=cid, provider=provider, version="v1", connector=factory()),
            rank=rank, tags=(family, provider, "market_intelligence"),
        )
        for cid, provider, rank, family, factory in _CONNECTOR_SPECS
    )


__all__ = ['CANON_MARKET_INTELLIGENCE_REGISTRY_BUNDLE', 'build_market_intelligence_registry_entries', 'market_intelligence_connector_catalog']
