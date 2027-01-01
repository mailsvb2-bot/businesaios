"""Actual signed local owner discovery; explicitly isolated synthetic fixture."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from contracts.event_store import BUSINESS_FACT_EVENT_TYPE
from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    if (not runtime.name.startswith("businessaios-owner-cost-proof-") or
            Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data" or
            os.environ.get("STORAGE_BACKEND") != "sqlite" or not (runtime / "bundle.js").is_file()):
        raise RuntimeError("isolated_loopback_discovery_fixture_required")
    fixture = build_cost_proof_fixture()
    app = fixture.surface.http_app
    store = fixture.surface.dependency_container.canonical_business_event_store()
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
        return {"facts": len(tuple(store.iter_events(tenant_id=fixture.scope["tenant_id"], start_ms=0, event_type=BUSINESS_FACT_EVENT_TYPE))), "calls": fixture.calls}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
