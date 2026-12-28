from __future__ import annotations

from shared.alias_modules import install_canonical_module_aliases

CANON_GROWTH_CORE_ALIAS_NAMESPACE = True

_ALIAS_MAP = {
    "growth_cycle": "growth.core.growth_engine",
    "growth_memory": "growth.core.growth_engine",
    "growth_plan_builder": "growth.core.growth_engine",
    "growth_state_transition": "growth.core.growth_engine",
    "opportunity_detector": "growth.core.growth_engine",
    "opportunity_ranker": "growth.core.growth_engine",
    "revenue_feedback_loop": "growth.core.growth_engine",
    "state_snapshot": "growth.core.growth_engine",
    "opportunity_registry": "shared.registry",
}

_PUBLIC_ATTRS = {
    "GrowthCycle": ("growth.core.growth_engine", "GrowthCycle"),
    "GrowthEngine": ("growth.core.growth_engine", "GrowthEngine"),
    "GrowthMemory": ("growth.core.growth_engine", "GrowthMemory"),
    "GrowthPlanBuilder": ("growth.core.growth_engine", "GrowthPlanBuilder"),
    "GrowthStateTransition": ("growth.core.growth_engine", "GrowthStateTransition"),
    "OpportunityDetector": ("growth.core.growth_engine", "OpportunityDetector"),
    "OpportunityRanker": ("growth.core.growth_engine", "OpportunityRanker"),
    "OpportunityRegistry": ("shared.registry", "OpportunityRegistry"),
    "RevenueFeedbackLoop": ("growth.core.growth_engine", "RevenueFeedbackLoop"),
    "StateSnapshot": ("growth.core.growth_engine", "StateSnapshot"),
}


__getattr__ = install_canonical_module_aliases(__name__, _ALIAS_MAP, _PUBLIC_ATTRS)


__all__ = ["CANON_GROWTH_CORE_ALIAS_NAMESPACE", *sorted(_PUBLIC_ATTRS)]
