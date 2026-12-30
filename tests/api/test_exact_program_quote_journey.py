"""Actual signed program offer preparation; two currencies, no payment or external provider."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment
from tests.api.test_crm_owner_work_journey import build_crm_fixture


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_exact_program_quote_journey(tmp_path, backend):
    env = {
        **_clean_test_environment(),
        "APP_ENV": "dev",
        "ENV": "dev",
        "RUN_MODE": "demo",
        "STORAGE_BACKEND": "sqlite",
        "DATA_DIR": str(tmp_path),
        "BUSINESAIOS_DATA_DIR": str(tmp_path),
        "BUSINESAIOS_HOME": str(tmp_path / "home"),
        "RUNTIME_DIR": str(tmp_path / "runtime"),
        "TENANT_ID": "parent-tenant",
        "BUSINESAIOS_ALLOW_NETWORK": "0",
        "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
        "API_CONTROL_PLANE_API_KEY_PEPPER": "isolated-proof-pepper",
        "BUSINESAIOS_API_IDEMPOTENCY_PATH": str(tmp_path / "api-idem.db"),
        "BUSINESAIOS_API_KEY_STORE_PATH": str(tmp_path / "keys.json"),
        "BUSINESAIOS_TENANT_REGISTRY_PATH": str(tmp_path / "tenants.json"),
        "BAI_LEAD_WORK_ENABLED": "1",
        "BAI_BUSINESS_ROLE_BINDINGS_ENABLED": "1",
        "BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED": "1",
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
    assert "EXACT_PROGRAM_QUOTE_VERIFIED" in result.stdout


class SyntheticCatalog:
    def __init__(self):
        self.rub = 400
        self.stars = 25

    def resolve(self, *, key):
        from core.offers.offer_types import OfferSummary

        return SimpleNamespace(
            id="synthetic-dual-catalog@v1",
            list_offers=lambda: [
                OfferSummary(
                    offer_id="dual",
                    title="Dual currency offer",
                    base_price_rub=self.rub,
                    meta={
                        "tenant_id": key.tenant_id,
                        "business_id": key.business_id,
                        "program_id": key.product_id,
                        "price_stars": self.stars,
                    },
                )
            ],
        )


def build_quote_fixture():
    from runtime import executor_api_support

    offers = SyntheticCatalog()
    original = executor_api_support.build_canonical_program_commerce
    composition = []

    def compose(**kwargs):
        result = original(**kwargs)
        result[1].offers = offers
        composition.append(result)
        return result

    with patch.object(executor_api_support, "build_canonical_program_commerce", compose):
        f = build_crm_fixture()
    programs, purchases, checkout, settlement, paid_access = composition[-1]
    assert checkout is None and settlement is None and paid_access is None
    program = programs.publish(
        **f.scope,
        actor_id=f.actor,
        title="Synthetic digital service",
        access_mode="paid",
        idempotency_key="fixture-program",
        lessons=[{"title": "Material", "content_kind": "text", "content_ref": "Synthetic material"}],
    )
    leads = {
        key: f.create(f.business, key, "qualified")
        for key in ("quote-desktop", "quote-mobile", "stale-desktop", "stale-mobile")
    }
    return SimpleNamespace(**locals())


def _run():
    fixture = build_quote_fixture()
    f, purchases, program, offers = fixture.f, fixture.purchases, fixture.program, fixture.offers
    base = "/business-workspace/commercial"
    with TestClient(f.surface.http_app, base_url="https://testserver") as client:

        def quotes():
            response = client.get(base + "/offers/" + program["id"], headers=f.owner)
            assert response.status_code == 200, response.text
            return {row["currency"]: row for row in response.json()["offers"]}

        def body(lead, key, quote):
            return {
                "lead_id": lead.lead_id,
                "customer_id": lead.customer_id,
                "program_id": program["id"],
                "offer_id": quote["offer_id"],
                "offer_fingerprint": quote["fingerprint"],
                "currency": quote["currency"],
                "idempotency_key": key,
            }

        first = quotes()
        assert (
            set(first) == {"RUB", "XTR"}
            and first["RUB"]["amount_minor"] == 40000
            and first["XTR"]["amount_minor"] == 25
        )
        stale = body(fixture.leads["stale-desktop"], "stale-quote", first["RUB"])
        offers.rub = 650
        result = client.post(base + "/orders", headers=f.owner, json=stale)
        assert result.status_code == 409, result.text
        assert purchases.orders.list_for_business(**f.scope) == ()
        assert purchases.invoices.list_for_business(**f.scope) == ()
        second = quotes()
        for currency, lead_id, key in (("XTR", "quote-desktop", "stars-order"), ("RUB", "quote-mobile", "rub-order")):
            quote = second[currency]
            req = body(fixture.leads[lead_id], key, quote)
            response = client.post(base + "/orders", headers=f.owner, json=req)
            assert response.status_code == 200, response.text
            saved = response.json()
            assert (
                saved["currency"] == currency
                and saved["offer_fingerprint"] == quote["fingerprint"]
                and saved["amount_minor"] == quote["amount_minor"]
                and saved["paid_minor"] == 0
            )
            persisted = client.get(base + "/orders/" + saved["order_id"], headers=f.owner).json()
            assert persisted["offer_fingerprint"] == quote["fingerprint"] and persisted["currency"] == currency
            assert client.post(base + "/orders", headers=f.owner, json=req).json() == saved
            conflict = client.post(base + "/orders", headers=f.owner, json={**req, "offer_fingerprint": "0" * 64})
            assert conflict.status_code == 409, conflict.text
            flipped = client.post(
                base + "/orders", headers=f.owner, json={**req, "currency": ("RUB" if currency == "XTR" else "XTR")}
            )
            assert flipped.status_code == 409, flipped.text
        offers.rub = 900
        replay = body(fixture.leads["quote-mobile"], "rub-order", second["RUB"])
        assert client.post(base + "/orders", headers=f.owner, json=replay).json()["amount_minor"] == 65000
        assert len(purchases.orders.list_for_business(**f.scope)) == 2
        assert len(purchases.invoices.list_for_business(**f.scope)) == 2
    print("EXACT_PROGRAM_QUOTE_VERIFIED")


if __name__ == "__main__":
    _run()
