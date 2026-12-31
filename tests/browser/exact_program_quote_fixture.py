"""Actual signed program quote and synthetic unpaid invoice browser fixture."""

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_exact_program_quote_journey import build_quote_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    data = runtime / "data"
    assert (
        runtime.name.startswith("bai-program-quote-browser-proof-")
        and Path(os.environ["DATA_DIR"]).resolve() == data
        and os.environ.get("BUSINESAIOS_ALLOW_NETWORK") == "0"
    )
    if os.environ.get("STORAGE_BACKEND") == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert os.environ.get("STORAGE_BACKEND") == "sqlite"
    fixture = build_quote_fixture()
    f = fixture.f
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
            "program_id": fixture.program["id"],
        }

    @app.post("/__fixture__/price-change/{kind}")
    def price_change(kind: str):
        assert kind in {"RUB", "XTR"}
        if kind == "RUB":
            fixture.offers.rub += 100
        else:
            fixture.offers.stars += 5
        return {"synthetic": True}

    @app.post("/__fixture__/interrupt-next/{operation}")
    def interrupt_next(operation: str):
        assert operation in {"create", "issue"} and not getattr(fixture, "interrupted", False)
        original = getattr(fixture.purchases.invoices, operation)

        def fail_once(**kwargs):
            setattr(fixture.purchases.invoices, operation, original)
            fixture.interrupted = False
            raise RuntimeError("synthetic_invoice_interrupted")

        fixture.interrupted = True
        setattr(fixture.purchases.invoices, operation, fail_once)
        return {"synthetic": True}

    @app.get("/__fixture__/counts")
    def counts():
        return {
            "orders": len(fixture.purchases.orders.list_for_business(**f.scope)),
            "invoices": len(fixture.purchases.invoices.list_for_business(**f.scope)),
        }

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
