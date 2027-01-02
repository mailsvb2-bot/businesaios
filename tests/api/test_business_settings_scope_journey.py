"""Signed owner settings proof using only isolated synthetic business fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_business_settings_scope_signed(tmp_path, backend):
    env = {
        **_clean_test_environment(tmp_path),
        "APP_ENV": "dev",
        "ENV": "dev",
        "RUN_MODE": "demo",
        "STORAGE_BACKEND": "sqlite",
        "DATA_DIR": str(tmp_path),
        "BUSINESAIOS_DATA_DIR": str(tmp_path),
        "BUSINESAIOS_HOME": str(tmp_path / "home"),
        "RUNTIME_DIR": str(tmp_path / "runtime"),
        "TENANT_ID": "proof-tenant",
        "BAI_UNIFIED_ORGANIZATION_SETTINGS_ENABLED": "1",
        "BAI_ORGANIZATION_NAME_CANONICAL_ENABLED": "1",
        "BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED": "1",
        "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
        "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-settings-proof",
        "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(tmp_path / "api-idem.db"),
        "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "keys.json"),
        "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenants.json"),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    if backend == "postgres":
        dsn = os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
        u = urlparse(dsn)
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
        env.update(STORAGE_BACKEND="postgres", POSTGRES_DSN=dsn, BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BUSINESS_SETTINGS_SCOPE_VERIFIED" in result.stdout


def build_fixture():
    from adapters.api.fastapi import public_site_routes
    from application.organization.registry import OrganizationRegistry
    from application.public_site.cta_intake import CTALandingIntakeService
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore

    data = Path(os.environ["DATA_DIR"])
    path = data / "settings-proof-intake.jsonl"
    tenant, actor = "settings-proof-tenant", "settings-proof-owner"
    businesses = {"studio": "Studio A", "service": "Service B"}
    path.write_text(
        "".join(
            json.dumps(
                {
                    "intake_id": "fixture-" + bid,
                    "tenant_id": tenant,
                    "business_id": bid,
                    "business_profile": {"name": name},
                    "business_settings": {"timezone_name": "Europe/Moscow"},
                    "settings_revision": 0,
                }
            )
            + "\n"
            for bid, name in businesses.items()
        ),
        encoding="utf-8",
    )
    with patch.object(
        public_site_routes, "CTALandingIntakeService", partial(CTALandingIntakeService, storage_path=str(path))
    ):
        surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    registry = OrganizationRegistry(
        event_store=store, idempotency_store=SQLiteIdempotencyStore(data / "settings-claims.sqlite")
    )
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-settings-proof"))
    headers = {}
    for bid, name in businesses.items():
        registry.create(tenant_id=tenant, business_id=bid, organization_id=bid, idempotency_key=bid, name=name)
        store.append_event(
            {
                "tenant_id": tenant,
                "event_type": "admin_role_set",
                "user_id": "admin",
                "payload": {"target_user_id": actor, "role": "owner", "business_id": bid, "enabled": True},
            }
        )
        headers[bid] = {"x-api-key": policy.issue_owner_session(tenant_id=tenant, business_id=bid, subject=actor)[1]}
    store.append_event(
        {
            "tenant_id": tenant,
            "event_type": "admin_role_set",
            "user_id": "admin",
            "payload": {
                "target_user_id": "service-only-staff",
                "role": "operator",
                "business_id": "service",
                "enabled": True,
            },
        }
    )

    def setting(key, value, bid=None):
        store.append_event(
            {
                "tenant_id": tenant,
                "user_id": actor,
                "event_type": "business_admin@v1",
                "payload": {"step": "setting_set", "key": key, "value": value, **({"business_id": bid} if bid else {})},
            }
        )

    setting("greeting", "Legacy tenant greeting")
    setting("offer_url", "https://legacy.invalid")
    setting("partner_budget_limit_minor.rub", "99999")
    setting("offer_url", "https://studio.invalid", "studio")
    setting("partner_budget_limit_minor.rub", "1000", "studio")
    setting("retention_days", "15", "studio")
    setting("greeting", "Studio greeting", "studio")
    setting("offer_url", "https://service.invalid", "service")
    setting("partner_budget_limit_minor.rub", "2000", "service")
    setting("retention_days", "30", "service")
    setting("other_only", "Service only", "service")
    return SimpleNamespace(**locals())


def assert_view(view, bid):
    assert view["business_id"] == bid
    settings = view["operational_settings"]
    expected = {
        "offer_url": "https://" + bid + ".invalid",
        "partner_budget_limit_minor.rub": "1000" if bid == "studio" else "2000",
        "retention_days": "15" if bid == "studio" else "30",
    }
    expected.update({"greeting": "Studio greeting"} if bid == "studio" else {"other_only": "Service only"})
    assert settings == expected, (bid, settings)
    assert view["legacy_tenant_operational_settings"] == {"greeting": "Legacy tenant greeting"}
    assert view["permissions"]["members"] == (1 if bid == "studio" else 2)


def _run():
    f = build_fixture()
    with TestClient(f.surface.http_app, base_url="https://testserver") as client:
        views = {}
        for bid, headers in f.headers.items():
            r = client.get("/business-workspace/settings", headers=headers)
            assert r.status_code == 200, r.text
            view = r.json()
            assert_view(view, bid)
            # Lazy timezone hydration and name revision have the same canonical owner.
            assert view["organization_updated_at_ms"] == view["organization"]["updated_at_ms"]
            views[bid] = view
        before = views["studio"]
        body = {
            "business_name": "Studio updated",
            "activity_description": "Synthetic owner profile",
            "timezone_name": "Asia/Dubai",
            "expected_revision": before["revision"],
            "expected_organization_updated_at_ms": before["organization_updated_at_ms"],
        }
        receipt = client.post(
            "/business-workspace/settings", json=body,
            headers={**f.headers["studio"], "x-idempotency-key": "settings-canonical-owner-proof"},
        )
        assert receipt.status_code == 200, receipt.text
        latest = client.get("/business-workspace/settings", headers=f.headers["studio"])
        assert latest.status_code == 200, latest.text
        current = latest.json()
        assert_view(current, "studio")
        assert current["revision"] == before["revision"] + 1 == receipt.json()["revision"]
        for field in ("business_name", "activity_description", "timezone_name"):
            assert current[field] == body[field] == receipt.json()[field]
        assert current["organization"]["name"] == body["business_name"]
        assert current["organization_updated_at_ms"] == current["organization"]["updated_at_ms"] == receipt.json()["organization_updated_at_ms"]
        foreign = client.get("/business-workspace/settings", headers=f.headers["service"])
        assert foreign.status_code == 200
        assert foreign.json() == views["service"]
    print("BUSINESS_SETTINGS_SCOPE_VERIFIED")


if __name__ == "__main__":
    _run()
