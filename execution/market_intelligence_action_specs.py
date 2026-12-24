from __future__ import annotations

from contracts.platforms.market_intelligence_provider_catalog import MARKET_INTELLIGENCE_ACTION_TO_FAMILY

CANON_MARKET_INTELLIGENCE_ACTION_SPECS = True

_NOTES = {
    'sync_marketplace_catalog': ('read-only marketplace intelligence ingestion', 'evidence-only; must not emit decisions'),
    'sync_ads_library': ('read-only ad library ingestion', 'evidence-only; must not emit decisions'),
    'sync_competitor_analytics': ('read-only competitor analytics ingestion',),
    'sync_search_intelligence': ('read-only search and trends ingestion',),
    'sync_professional_discussions': ('read-only professional network ingestion',),
    'sync_content_publications': ('read-only content platform ingestion',),
    'sync_app_store_intelligence': ('read-only app-store intelligence ingestion',),
    'sync_review_intelligence': ('read-only reviews ingestion',),
    'crawl_competitor_landing': ('read-only landing-page crawl',),
    'sync_video_platform': ('read-only video-platform intelligence',),
    'sync_ads_spy_intelligence': ('read-only e-commerce ads-spy intelligence',),
    'sync_newsletter_intelligence': ('read-only newsletter and offer ingestion',),
}


def build_market_intelligence_action_specs():
    from execution.action_contracts import ActionSpec

    return {
        action: ActionSpec(
            action_type=action, action_class='market_intelligence_read', externally_verified=True,
            idempotent=True, bounded_by_blast_radius=True, prod_ready=False, notes=_NOTES[action],
        )
        for action in MARKET_INTELLIGENCE_ACTION_TO_FAMILY
    }


__all__ = ['CANON_MARKET_INTELLIGENCE_ACTION_SPECS', 'build_market_intelligence_action_specs']
