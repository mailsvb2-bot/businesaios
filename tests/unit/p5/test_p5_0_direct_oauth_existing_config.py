"""P5-0: Yandex Direct OAuth uses the project's existing config names (YANDEX_DIRECT_CLIENT_ID,
YANDEX_DIRECT_CLIENT_SECRET_REF, BAI_AD_OAUTH_REDIRECT_URI / BAI_DOMAIN); the code exchange stays in the owner
route (connection setup, each business binds its own cabinet). No duplicate YANDEX_DIRECT_REDIRECT_URI."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

import adapters.api.fastapi.business_workspace_acquisition_routes as routes

ROOT = Path(__file__).resolve().parents[3]


def test_redirect_comes_from_the_existing_ad_oauth_config(monkeypatch):
    monkeypatch.delenv("BAI_AD_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("BAI_DOMAIN", "ws.example")
    assert routes._direct_redirect_uri() == "https://ws.example/oauth/yandex-direct/callback"
    monkeypatch.setenv("BAI_AD_OAUTH_REDIRECT_URI", "https://app.example/oauth/yandex-direct/callback")
    assert routes._direct_redirect_uri() == "https://app.example/oauth/yandex-direct/callback"
    monkeypatch.setenv("BAI_AD_OAUTH_REDIRECT_URI", "http://insecure/cb")
    with pytest.raises(HTTPException) as exc:
        routes._direct_redirect_uri()
    assert exc.value.status_code == 409
    monkeypatch.delenv("BAI_AD_OAUTH_REDIRECT_URI")
    monkeypatch.delenv("BAI_DOMAIN")
    with pytest.raises(HTTPException):
        routes._direct_redirect_uri()


def test_no_duplicate_redirect_variable_and_ui_opens_ads_on_return():
    hits = subprocess.run(["git", "grep", "-l", "YANDEX_DIRECT_REDIRECT_URI", "--", ":!tests", ":!canon"], cwd=ROOT, capture_output=True, text=True).stdout
    assert hits.strip() == ""
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "/oauth\\/yandex-direct\\/callback" in app and 'DIRECT_OAUTH_RETURN ? "ads"' in app
    wiring = (ROOT / "runtime/ads/connector_wiring.py").read_text(encoding="utf-8")
    assert "YANDEX_DIRECT_CLIENT_ID" in wiring and "YANDEX_DIRECT_CLIENT_SECRET_REF" in wiring
