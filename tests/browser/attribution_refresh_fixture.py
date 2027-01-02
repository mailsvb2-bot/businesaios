"""Synthetic owner-recorded sales, canonical signed read-only first-party analytics."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_crm_owner_work_journey import build_crm_fixture
from tests.integration.api.test_first_party_sales_attribution import append


def main():
    runtime = Path(sys.argv[1]).resolve()
    assert runtime.name.startswith("bai-attribution-refresh-proof-")
    assert Path(os.environ["DATA_DIR"]).resolve() == runtime / "data"
    assert os.environ.get("BUSINESAIOS_ALLOW_NETWORK") == "0"
    backend = os.environ["STORAGE_BACKEND"]
    if backend == "postgres":
        u = urlparse(os.environ["POSTGRES_DSN"])
        assert (u.hostname, u.username, u.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    else:
        assert backend == "sqlite"
    f = build_crm_fixture()
    assert type(f.store).__name__ == ("PostgresEventStore" if backend == "postgres" else "SqliteEventStore")
    scopes = {"desktop": {**f.scope, "key": f.owner["x-api-key"]},
              "mobile": {"tenant_id": f.tenant, "business_id": "foreign", "key": f.foreign["x-api-key"]}}
    now = int(time.time() * 1000) - 10000
    changed = set()

    def fact(case, event_type, tick, step, **kw):
        sc = scopes[case]
        append(f.store, sc["tenant_id"], sc["business_id"], now + tick, event_type, {"step": step, **kw})

    def supply(case, product, amount, tick):
        scope = {k: v for k, v in scopes[case].items() if k != "key"} | {
            "scope_type": "OFFERING", "offering_id": product, "direction_id": "direction"}
        slot, campaign, token, customer = f"slot-{product}", f"campaign-{product}", f"token-{product}", f"customer-{product}"
        fact(case, "bookings@v1", tick, "slot_opened", slot_id=slot, offering_id=product, direction_id="direction")
        fact(case, "bookings@v1", tick + 1, "promotion_saved", slot_id=slot, promotion_id=campaign,
             offering_id=product, direction_id="direction", source_token=token, channel="telegram",
             scope_type="OFFERING", commercial_scope=scope)
        fact(case, "bookings@v1", tick + 2, "booked", promotion_id=campaign, slot_id=slot, source_token=token,
             customer_id=customer, commercial_scope=scope, scope_type="OFFERING")
        fact(case, "business_admin@v1", tick + 3, "payment_recorded", payment_id=f"payment-{product}",
             customer_id=customer, offering_id=product, direction_id="direction", currency="RUB", amount_minor=amount)

    for case in scopes:
        supply(case, "product-one", 10000, 10)
        supply(case, "product-two", 20000, 20)
    app = f.surface.http_app

    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle():
        return FileResponse(runtime / "bundle.js", media_type="application/javascript")

    @app.get("/styles.css")
    def styles():
        return FileResponse(runtime / "styles.css", media_type="text/css")

    @app.get("/__fixture__/scope")
    def configuration():
        return scopes

    @app.post("/__fixture__/change/{case}/{phase}")
    def change(case: str, phase: int):
        assert case in scopes and phase in (1, 2) and (case, phase) not in changed
        assert phase == 1 or (case, 1) in changed
        changed.add((case, phase))
        # Independent synthetic owner records already persisted in the same canonical fact log.
        fact(case, "business_admin@v1", 30 if phase == 1 else 50, "payment_refunded", payment_id="payment-product-one",
             refund_id=f"refund-{phase}", amount_minor=2500)
        if phase == 1:
            supply(case, "product-three", 33000, 40)
        return {"fixture_only": True}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
