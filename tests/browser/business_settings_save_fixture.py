"""Signed owner settings save UI, actual runtime/HTTPS and isolated synthetic storage."""

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_business_settings_scope_journey import build_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert (
        runtime.name.startswith("bai-settings-save-proof-")
        and Path(os.environ["DATA_DIR"]).resolve() == data
        and os.environ.get("BUSINESAIOS_ALLOW_NETWORK") == "0"
    )
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert os.environ.get("STORAGE_BACKEND") == "sqlite"
    f = build_fixture()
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
        return {"tenant_id": f.tenant, "headers": f.headers}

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
