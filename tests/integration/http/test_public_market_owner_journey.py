"""Owner onboarding -> authenticated data read -> actual market loop and source evidence."""
from __future__ import annotations

from fastapi.testclient import TestClient

from bootstrap.http_boot_surface import build_http_boot_surface
from runtime._internal.market_intelligence.http_transport import CanonicalHttpTransport, HttpResponse


def test_owner_public_market_observation_through_actual_runtime(tmp_path, monkeypatch):
    for name in ("APP_PROFILE", "APP_ENV", "ENV"):
        monkeypatch.setenv(name, "api" if name == "APP_PROFILE" else "dev")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APP_RUNTIME_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("BUSINESAIOS_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BUSINESAIOS_API_KEY_STORE_PATH", str(tmp_path / "api_keys.json"))
    monkeypatch.setenv("BUSINESAIOS_TENANT_REGISTRY_PATH", str(tmp_path / "tenant_registry.json"))
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", "public-market-e2e-pepper")
    calls = []

    def provider(self, source, req):
        assert source == "github_open_products"
        assert req.url == "https://api.github.com/search/repositories"
        assert req.method == "GET" and "Authorization" not in req.headers
        calls.append(req.params)
        return HttpResponse(200, {}, "", {"total_count": 1, "incomplete_results": False, "items": [
            {"id": 123, "full_name": "example/appointments", "private": False, "visibility": "public",
             "html_url": "https://github.com/example/appointments", "description": "Public project",
             "stargazers_count": 12, "forks_count": 3, "open_issues_count": 1,
             "updated_at": "2026-12-01T10:00:00Z"},
        ]}, requested_at="2026-12-23T21:00:00Z")

    monkeypatch.setattr(CanonicalHttpTransport, "execute", provider)
    surface = build_http_boot_surface()
    with TestClient(surface.http_app, base_url="https://testserver") as client:
        cta = client.post("/public-site/cta/start", json={
            "business_name": "Synthetic Public Market Owner", "industry": "services", "city": "Test",
            "goal": "growth", "selected_providers": [], "autonomy_mode": "advisor",
        })
        assert cta.status_code == 200, cta.text
        owner = cta.json()
        path = "/business-workspace/discovery/public-market-observations"
        body = {"query": "appointment scheduling", "confirmed_public_query": True}
        headers = {"X-API-Key": owner["owner_session"]["api_key"], "X-Idempotency-Key": "public-observation-owner-1"}
        anonymous = client.post(path, json=body)
        assert anonymous.status_code in {401, 403}
        foreign = client.post(path, headers=headers, json={**body, "business_id": "foreign"})
        assert foreign.status_code == 422
        invalid = client.post(path, headers=headers, json={**body, "query": "user@example.invalid"})
        assert invalid.status_code == 422
        assert not calls
        result = client.post(path, headers=headers, json=body)
        assert result.status_code == 200, result.text
        actual = result.json()
        assert actual["status"] == "verified_observation", actual
        assert len(calls) == 1, actual
        assert actual["records"][0]["title"] == "example/appointments"
        assert actual["records"][0]["stars"] == 12
        assert "not buyers" in actual["summary"]["interpretation"]
        assert actual["business_id"] == owner["business_id"]
        assert not actual["commercial_action_executed"] and not actual["ad_spend"]
        assert "telemetry_snapshot" not in actual
        replay = client.post(path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()["observation_id"] == actual["observation_id"], replay.text
        assert replay.json()["summary"]["observation_replayed"] is True
        assert replay.json()["summary"]["observed_at"] == actual["summary"]["observed_at"]
        assert replay.json()["records"] == actual["records"]
        assert len(calls) == 1
        changed = client.post(path, headers=headers, json={**body, "query": "calendar application"})
        assert changed.status_code == 409 and len(calls) == 1
