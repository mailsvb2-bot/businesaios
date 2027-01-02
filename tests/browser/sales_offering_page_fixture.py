"""Canonical signed, isolated unpaid order via a second-page commercial offering."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.business_flows import admin, catalog
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime import executor_api_support
from tests.integration.api.test_phase18_commercial_context_journey import _build


def main():
    runtime = Path(sys.argv[1]).resolve()
    assert runtime.name.startswith("bai-sales-offering-page-proof-")
    assert Path(os.environ["DATA_DIR"]).resolve() == runtime / "data"
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    backend = os.environ["STORAGE_BACKEND"]
    if backend == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert backend == "sqlite"
    composition = []
    build = executor_api_support.build_canonical_program_commerce

    def commerce(**kw):
        result = build(**kw)
        composition.append(result)
        return result

    with patch.object(executor_api_support, "build_canonical_program_commerce", commerce):
        surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    assert type(store).__name__ == ("PostgresEventStore" if backend == "postgres" else "SqliteEventStore")
    _, purchases, checkout, settlement, paid_access = composition[-1]
    assert checkout is settlement is paid_access is None
    org = OrganizationRegistry(event_store=store, idempotency_store=SQLiteIdempotencyStore(runtime / "claims.sqlite"))
    actor = "owner"
    tenant = "tenant-a"
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    scopes, facts = {}, {}
    stamp = int(time.time() * 1000) - 10000

    def track(name, fact):
        facts[name].append(fact)
        sc = scopes[name]
        store.append_event({"tenant_id": tenant, "event_type": "business_admin@v1", "user_id": actor,
                            "timestamp_ms": stamp + len(facts[name]), "payload": {**fact, "business_id": sc["business_id"]}})

    for name in ("desktop", "mobile", "foreign"):
        scope = {"tenant_id": tenant, "business_id": name}
        org.create(**scope, organization_id=name, idempotency_key=name, timezone_name="Europe/Berlin")
        store.append_event({"tenant_id": tenant, "event_type": "admin_role_set", "user_id": "admin",
                            "payload": {"target_user_id": actor, "role": "owner", "business_id": name, "enabled": True}})
        with patch("tests.integration.api.test_phase18_commercial_context_journey.InMemorySecretVault", return_value=purchases.customers._pii):
            ctx = _build(store, verified_ingress=True, scope=scope)
        scopes[name] = {**scope, "key": keys.issue_owner_session(**scope, subject=actor)[1], "lead_id": ctx["lead"].lead_id}
        facts[name] = []
        for i in range(52 if name != "foreign" else 1):
            title = f"Service {name} {i:02}"
            fact = catalog.create_offering(catalog.replay(facts[name]), f"individual | {title} | Synthetic")
            track(name, fact)
            if i in (0, 51):
                track(name, admin.set_price(admin.replay(facts[name]), f"{title} | {1000+i} RUB"))
            if i == 51:
                scopes[name]["target"] = fact["offering_id"]
    app = surface.http_app

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def style():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def configuration():
        return scopes

    @app.post("/__fixture__/change/{name}")
    def change(name: str):
        assert name in ("desktop", "mobile")
        fact = catalog.create_offering(catalog.replay(facts[name]), "individual | A new first offering | Synthetic")
        track(name, fact)
        return {"fixture_only": True}

    @app.get("/__fixture__/counts/{name}")
    def counts(name: str):
        sc = {k: scopes[name][k] for k in ("tenant_id", "business_id")}
        return {"orders": len(purchases.orders.list_for_business(**sc)), "invoices": len(purchases.invoices.list_for_business(**sc))}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
