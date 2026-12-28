from __future__ import annotations

from interfaces.web.common.http_response import HttpResponse


class SettingsHtmlController:
    def get_page(self, *, css_href: str, js_src: str, model_endpoint: str, save_endpoint: str) -> HttpResponse:
        body = self.build_page(css_href=css_href, js_src=js_src, model_endpoint=model_endpoint, save_endpoint=save_endpoint)
        return HttpResponse(status_code=200, content_type="text/html; charset=utf-8", body=body)


def build_settings_page(*, title, app_id, script_key, css_href, js_src, model_endpoint, save_endpoint):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><link rel="stylesheet" href="{css_href}"></head><body>'
            f'<div id="{app_id}"></div>'
            f'<script>window.{script_key}={{"modelEndpoint":"{model_endpoint}","saveEndpoint":"{save_endpoint}"}};</script>'
            f'<script src="{js_src}"></script></body></html>')
