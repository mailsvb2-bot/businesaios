from __future__ import annotations

from pathlib import Path

from interfaces.web.common.http_response import HttpResponse
from interfaces.web.settings.common.static_asset_reader import static_asset_response


class StaticController:
    def __init__(self, *, root: Path):
        self._root = root

    def get_css(self) -> HttpResponse:
        return static_asset_response(root=self._root, relative_path="interfaces/web/settings/messaging_preferences/static/channel_preferences.css", content_type="text/css; charset=utf-8")

    def get_js(self) -> HttpResponse:
        return static_asset_response(root=self._root, relative_path="interfaces/web/settings/messaging_preferences/static/channel_preferences.js", content_type="application/javascript; charset=utf-8")
