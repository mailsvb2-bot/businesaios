"""Loopback-only synthetic browser fixture; real canonical PG/API, no external transport."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from tests.integration.api.test_phase18_conversion_readiness import conversion_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    bundle = runtime / "bundle.js"
    dsn = os.environ.get("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN", "")
    address = urlparse(dsn)
    if (not runtime.is_dir() or not runtime.name.startswith("businessaios-conversion-proof-")
            or not bundle.is_file() or address.hostname != "127.0.0.1" or address.port in (None, 5432)
            or address.path != "/businesaios"):
        raise RuntimeError("isolated_loopback_conversion_fixture_required")
    with PostgresEventStore(dsn, enabled=True) as events:
        f = conversion_fixture(events, runtime)
        app = f.app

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
            return {"owner": {**f.scope, "key": f.owner}, "other": {"tenant_id": f.scope["tenant_id"], "business_id": "other-business", "key": f.other}, "order_id": f.order.order_id}

        @app.post("/__fixture__/capture")
        def capture():
            f.capture()
            return {"synthetic": True}

        @app.post("/__fixture__/complete")
        def complete():
            f.complete()
            return {"synthetic": True}

        @app.post("/__fixture__/reverse")
        def reverse():
            f.reversal["reversed"] = True
            return {"synthetic": True}

        @app.get("/__fixture__/counts")
        def counts():
            return {**f.calls, "append_seq": events.latest_append_seq(tenant_id=f.scope["tenant_id"])}

        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                    ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
