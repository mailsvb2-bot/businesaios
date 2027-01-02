"""Actual signed local DBM projection; explicitly isolated synthetic fixture."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.process_discovery.canonical_adapters import PROCESS_BLUEPRINT_EVENT, PROCESS_DECISION_BINDING_EVENT
from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    backend = os.environ.get("STORAGE_BACKEND")
    if backend == "postgres":
        dsn = urlparse(os.environ.get("POSTGRES_DSN", ""))
        if (dsn.hostname, dsn.username, dsn.path) != ("127.0.0.1", "bai_stage37", "/bai_stage37_proof"):
            raise RuntimeError("isolated_loopback_postgres_required")
    if (not runtime.name.startswith("businessaios-owner-cost-proof-") or
            Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data" or
            backend not in {"sqlite", "postgres"} or not (runtime / "bundle.js").is_file()):
        raise RuntimeError("isolated_loopback_dbm_fixture_required")
    fixture = build_cost_proof_fixture()
    app = fixture.surface.http_app
    store = fixture.surface.dependency_container.telemetry_event_store()
    @app.get("/")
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
        return {"owner": {**fixture.scope, "key": fixture.headers["x-api-key"]},
                "other": {"tenant_id": fixture.scope["tenant_id"], "business_id": "foreign", "key": fixture.foreign["x-api-key"]}}

    @app.get("/__fixture__/counts")
    def counts():
        def count(kind):
            return sum(1 for row in store.latest_events(tenant_id=fixture.scope["tenant_id"], event_type=kind, limit=100)
                       if row.get("payload", {}).get("business_id") == fixture.scope["business_id"])
        return {"blueprints": count(PROCESS_BLUEPRINT_EVENT), "bindings": count(PROCESS_DECISION_BINDING_EVENT), "calls": fixture.calls}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
