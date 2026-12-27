from __future__ import annotations

from interfaces.web.settings.common.html_controller import SettingsHtmlController
from interfaces.web.settings.messaging_preferences.html_page import build_page


class HtmlController(SettingsHtmlController):
    build_page = staticmethod(build_page)
