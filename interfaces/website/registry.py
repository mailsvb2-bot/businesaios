"""Declare website connector availability without advertising placeholder I/O."""

from interfaces.common.registry_capability_contract import build_registry_entry

CONNECTORS = {
    "site": build_registry_entry(
        name="site",
        status="not_implemented",
        action_types=("create_landing_page", "publish_service_page", "publish_article"),
    ),
    "analytics": build_registry_entry(name="analytics", status="not_implemented"),
    "cms_shopify": build_registry_entry(name="cms_shopify", status="not_implemented"),
    "cms_webflow": build_registry_entry(name="cms_webflow", status="not_implemented"),
    "cms_wordpress": build_registry_entry(name="cms_wordpress", status="not_implemented"),
    "form_events": build_registry_entry(name="form_events", status="not_implemented"),
}

__all__ = ["CONNECTORS"]
