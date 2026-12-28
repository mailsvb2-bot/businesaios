from __future__ import annotations

from interfaces.web.settings.common.html_controller import build_settings_page


def build_page(*, css_href: str, js_src: str, model_endpoint: str, save_endpoint: str) -> str:
    return build_settings_page(title="Alert Subscriptions", app_id="alert-subscriptions-app", script_key="__ALERT_SUBSCRIPTIONS__",
        css_href=css_href, js_src=js_src, model_endpoint=model_endpoint, save_endpoint=save_endpoint)
