"""Public aliases and settings HTML response keep canonical identity and behavior."""
import importlib

import pytest

from interfaces.web.common.http_response import HttpResponse


@pytest.mark.parametrize("name", ["growth.ads", "growth.core", "growth.landing", "ml", "ml.training"])
def test_historical_package_aliases_keep_canonical_module_export_identity(name, monkeypatch):
    package = importlib.import_module(name)
    for alias, target in package._ALIAS_MAP.items():
        expected = importlib.import_module(target)
        assert importlib.import_module(f"{name}.{alias}") is expected
        assert getattr(package, alias) is expected
    for exported, (module, attribute) in package._PUBLIC_ATTRS.items():
        expected = getattr(importlib.import_module(module), attribute)
        assert getattr(package, exported) is expected
        monkeypatch.delitem(package.__dict__, exported)
        assert getattr(package, exported) is expected
        assert package.__dict__[exported] is expected
        assert exported in package.__all__
    with pytest.raises(AttributeError, match="missing_canon_alias"):
        getattr(package, "missing_canon_alias")


@pytest.mark.parametrize("domain", ["alert_subscriptions", "messaging_preferences"])
def test_settings_html_controller_preserves_exact_response(domain):
    controller = importlib.import_module(f"interfaces.web.settings.{domain}_integration.html_controller")
    page = importlib.import_module(f"interfaces.web.settings.{domain}.html_page")
    inputs = {"css_href": "/style.css", "js_src": "/bundle.js",
              "model_endpoint": "/model", "save_endpoint": "/save"}
    expected = HttpResponse(status_code=200, content_type="text/html; charset=utf-8",
                            body=page.build_page(**inputs))
    assert controller.HtmlController().get_page(**inputs) == expected
