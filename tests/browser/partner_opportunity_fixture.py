"""Isolated actual owner API partner advisory with synthetic registered organizations."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.partner.registry import PartnerRegistry
from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    bundle = runtime / "bundle.js"
    if (not runtime.name.startswith("businessaios-owner-cost-proof-") or not bundle.is_file()
            or Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data"
            or os.environ.get("STORAGE_BACKEND") != "sqlite"):
        raise RuntimeError("isolated_loopback_partner_fixture_required")
    fixture = build_cost_proof_fixture()
    app = fixture.surface.http_app
    store = fixture.surface.dependency_container.canonical_business_event_store()
    partners = PartnerRegistry(event_store=store, idempotency_store=fixture.claims)
    ids = ("partner-public-a", "partner-competitor-b")
    for partner_id in ids:
        fixture.org.create(**fixture.scope, organization_id=partner_id, idempotency_key="org-" + partner_id)
        partners.create(**fixture.scope, partner_id=partner_id, party_kind="organization",
                        party_id=partner_id, idempotency_key="partner-" + partner_id)

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def javascript():
        return FileResponse(bundle, media_type="application/javascript")

    @app.get("/styles.css")
    def stylesheet():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def scope():
        return {"owner": {**fixture.scope, "key": fixture.headers["x-api-key"]},
                "other": {"tenant_id": fixture.scope["tenant_id"], "business_id": "foreign", "key": fixture.foreign["x-api-key"]},
                "partner_ids": ids}

    @app.get("/__fixture__/counts")
    def counts():
        return {"calls": fixture.calls, "expenses": len(fixture.registry.list_for_business(**fixture.scope)),
                "partners": len(partners.list_for_business(**fixture.scope)),
                "event_count": len(tuple(store.iter_events(tenant_id=fixture.scope["tenant_id"])))}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
