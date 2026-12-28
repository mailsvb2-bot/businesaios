from __future__ import annotations

from shared.alias_modules import install_canonical_module_aliases

CANON_GROWTH_LANDING_ALIAS_NAMESPACE = True

_ALIAS_MAP = {
    "cta_variant_builder": "growth.creative_engine",
    "form_variant_builder": "growth.creative_engine",
    "landing_ab_test_planner": "growth.creative_engine",
    "landing_copy_builder": "growth.creative_engine",
    "landing_layout_selector": "growth.creative_engine",
    "landing_page_factory": "growth.creative_engine",
    "landing_publish_service": "growth.creative_engine",
    "landing_template_registry": "growth.creative_engine",
    "local_proof_block_builder": "growth.creative_engine",
}

_PUBLIC_ATTRS = {
    "CtaVariantBuilder": ("growth.creative_engine", "CtaVariantBuilder"),
    "FormVariantBuilder": ("growth.creative_engine", "FormVariantBuilder"),
    "LandingAbTestPlanner": ("growth.creative_engine", "LandingAbTestPlanner"),
    "LandingCopyBuilder": ("growth.creative_engine", "LandingCopyBuilder"),
    "LandingLayoutSelector": ("growth.creative_engine", "LandingLayoutSelector"),
    "LandingPageFactory": ("growth.creative_engine", "LandingPageFactory"),
    "LandingPublishService": ("growth.creative_engine", "LandingPublishService"),
    "LandingTemplateRegistry": ("growth.creative_engine", "LandingTemplateRegistry"),
    "LocalProofBlockBuilder": ("growth.creative_engine", "LocalProofBlockBuilder"),
}


__getattr__ = install_canonical_module_aliases(__name__, _ALIAS_MAP, _PUBLIC_ATTRS)


__all__ = ["CANON_GROWTH_LANDING_ALIAS_NAMESPACE", *sorted(_PUBLIC_ATTRS)]
