from __future__ import annotations

from interfaces.web.settings.alert_subscriptions.html_page import build_page
from interfaces.web.settings.common.html_controller import SettingsHtmlController


class HtmlController(SettingsHtmlController):
    build_page = staticmethod(build_page)
