"""Synthetic signed isolated full-boot fixture; never run against live data."""
from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import pytest
import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.opportunity import OpportunityRegistry
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from core.growth.strategy.event_types import GROWTH_STRATEGY_GENERATED
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from test_market_funnel_strategy_proof import crowd_out_priority_evidence, setup


def main():
    runtime = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    if (not runtime.name.startswith("businessaios-market-intent-proof-")
            or Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data"
            or os.environ.get("STORAGE_BACKEND") not in {"sqlite", "postgres"} or os.environ.get("RUN_MODE") != "demo"
            or not (runtime / "bundle.js").is_file()):
        raise RuntimeError("isolated_loopback_market_fixture_required")
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        dsn = urlparse(os.environ["POSTGRES_DSN"])
        assert (dsn.hostname, dsn.username, dsn.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    app = surface.http_app
    with pytest.MonkeyPatch.context() as monkeypatch:
        evidence, _, headers, selection, fact, provider = setup(runtime / "data", monkeypatch, store, sys.argv[3])
        foreign_evidence_id = crowd_out_priority_evidence(evidence, selection) if os.environ.get("BAI_PROOF_CROWD_PRIORITY") == "1" else None
        tenant, business = "market-test-a", "business-a"
        policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=runtime / "data" / "keys.json", pepper="fixture"))
        now = int(datetime.now(UTC).timestamp()*1000)
        fact("admin_role_set", now, target_user_id="owner-b", role="owner", enabled=True)
        foreign_tenant, foreign_business = "market-test-b", "business-b"
        OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id=foreign_tenant, business_id=foreign_business, organization_id=foreign_business,
            name="Synthetic foreign business", idempotency_key="foreign-org")
        store.append_event({"tenant_id": foreign_tenant, "user_id": "owner-foreign", "event_type": "admin_role_set",
            "timestamp_ms": now, "payload": {"business_id": foreign_business, "target_user_id": "owner-foreign", "role": "owner", "enabled": True}})
        actor_key = policy.issue_owner_session(tenant_id=tenant, business_id=business, subject="owner-b")[1]
        foreign_key = policy.issue_owner_session(tenant_id=foreign_tenant, business_id=foreign_business, subject="owner-foreign")[1]
        config = {"owner": {"tenant_id": tenant, "business_id": business, "key": headers["X-API-Key"]},
            "actor": {"tenant_id": tenant, "business_id": business, "key": actor_key},
            "foreign": {"tenant_id": foreign_tenant, "business_id": foreign_business, "key": foreign_key},
            "selection": selection, "foreign_evidence_id": foreign_evidence_id}
        counter = 0

        @app.get("/__fixture__/market")
        def page():
            return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

        @app.get("/bundle.js")
        def javascript():
            return FileResponse(runtime / "bundle.js", media_type="application/javascript")

        @app.get("/styles.css")
        def stylesheet():
            return FileResponse(runtime / "styles.css", media_type="text/css")

        @app.get("/__fixture__/scope")
        def scope():
            return config

        @app.get("/__fixture__/counts")
        def counts():
            return {"plans": len(list(store.iter_events(tenant_id=tenant, event_type=GROWTH_STRATEGY_GENERATED))),
                    "foreign_plans": len(list(store.iter_events(tenant_id=foreign_tenant, event_type=GROWTH_STRATEGY_GENERATED))),
                    "provider_calls": len(provider.calls)}

        @app.post("/__fixture__/denominator")
        def denominator():
            nonlocal counter
            counter += 1
            fact("sales_pipeline@v1", int(datetime.now(UTC).timestamp()*1000)-100, step="lead_inbound", lead_id=f"synthetic-after-ack-{counter}")
            return {"changed": counter}

        @app.post("/__fixture__/archive")
        def archive(body: dict):
            registry = OpportunityRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
            view = registry.review_public_market_candidate(tenant_id=tenant, business_id=business,
                opportunity_id=body["opportunity_id"], actor_id="owner-a", expected_revision=body["revision"], review_decision="archive")
            return {"revision": view["revision"]}

        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning",
            ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
