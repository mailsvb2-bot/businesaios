from __future__ import annotations

from shared.alias_modules import install_canonical_module_aliases

CANON_GROWTH_ADS_ALIAS_NAMESPACE = True

_ALIAS_MAP = {
    "audience_builder": "growth.campaign_engine",
    "bid_strategy_selector": "growth.budget_engine",
    "budget_allocator": "growth.budget_engine",
    "campaign_factory": "growth.campaign_engine",
    "campaign_planner": "growth.campaign_engine",
    "campaign_template_registry": "growth.campaign_engine",
    "channel_selector": "growth.campaign_engine",
    "creative_brief_builder": "growth.creative_engine",
    "creative_variant_planner": "growth.creative_engine",
    "geo_targeting_planner": "growth.campaign_engine",
    "keyword_campaign_builder": "growth.campaign_engine",
    "performance_monitor": "growth.campaign_engine",
    "retargeting_planner": "growth.campaign_engine",
    "scale_winner_detector": "growth.campaign_engine",
    "underperforming_campaign_detector": "growth.campaign_engine",
}

_PUBLIC_ATTRS = {
    "AudienceBuilder": ("growth.campaign_engine", "AudienceBuilder"),
    "BidStrategySelector": ("growth.budget_engine", "BidStrategySelector"),
    "BudgetAllocator": ("growth.budget_engine", "BudgetAllocator"),
    "CampaignFactory": ("growth.campaign_engine", "CampaignFactory"),
    "CampaignPlanner": ("growth.campaign_engine", "CampaignPlanner"),
    "CampaignTemplateRegistry": ("growth.campaign_engine", "CampaignTemplateRegistry"),
    "ChannelSelector": ("growth.campaign_engine", "ChannelSelector"),
    "CreativeBriefBuilder": ("growth.creative_engine", "CreativeBriefBuilder"),
    "CreativeVariantPlanner": ("growth.creative_engine", "CreativeVariantPlanner"),
    "GeoTargetingPlanner": ("growth.campaign_engine", "GeoTargetingPlanner"),
    "KeywordCampaignBuilder": ("growth.campaign_engine", "KeywordCampaignBuilder"),
    "PerformanceMonitor": ("growth.campaign_engine", "PerformanceMonitor"),
    "RetargetingPlanner": ("growth.campaign_engine", "RetargetingPlanner"),
    "ScaleWinnerDetector": ("growth.campaign_engine", "ScaleWinnerDetector"),
    "UnderperformingCampaignDetector": ("growth.campaign_engine", "UnderperformingCampaignDetector"),
}


__getattr__ = install_canonical_module_aliases(__name__, _ALIAS_MAP, _PUBLIC_ATTRS)


__all__ = ["CANON_GROWTH_ADS_ALIAS_NAMESPACE", *sorted(_PUBLIC_ATTRS)]
