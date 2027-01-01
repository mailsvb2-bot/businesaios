"""Actual signed read-only Growth history browser, isolated synthetic concurrent qualification only."""

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_crm_owner_work_journey import build_crm_fixture
from tests.api.test_growth_history_owner_journey import seed_growth_history


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert (
        runtime.name.startswith("bai-growth-history-browser-proof-")
        and Path(os.environ["DATA_DIR"]).resolve() == data
        and os.environ.get("BUSINESAIOS_ALLOW_NETWORK") == "0"
    )
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert os.environ.get("STORAGE_BACKEND") == "sqlite"
    f = build_crm_fixture()
    seed_growth_history(f)
    app = f.surface.http_app

    @app.get("/")
    def page():
        return HTMLResponse(
            '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>'
        )

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def stylesheet():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def scope():
        return {
            "owner": {**f.scope, "key": f.owner["x-api-key"]},
            "other": {"tenant_id": f.tenant, "business_id": "foreign", "key": f.foreign["x-api-key"]},
        }

    @app.post("/__fixture__/concurrent-growth/{lid}")
    def concurrent(lid: str):
        assert lid in {f"history-{i:03d}" for i in range(53)}
        f.leads.record_work(
            **f.scope,
            lead_id=lid,
            actor_id=f.actor,
            idempotency_key="fixture-concurrent-" + lid,
            status="qualified",
        )
        return {"synthetic": True}

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(sys.argv[2]),
        log_level="warning",
        ssl_certfile=str(runtime / "cert.pem"),
        ssl_keyfile=str(runtime / "key.pem"),
    )


if __name__ == "__main__":
    main()
