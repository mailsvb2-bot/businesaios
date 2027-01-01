"""Actual full boot/API plus private synthetic payment setup, TLS loopback only."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_owner_cost_statement_journey import build_cost_proof_fixture, seed_cost_inventory


def main():
    runtime=Path(sys.argv[1]).resolve();bundle=runtime/"bundle.js"
    inventory=os.environ.get("BAI_COST_INVENTORY_PROOF")=="1"
    backend=os.environ.get("STORAGE_BACKEND")
    if backend=="postgres" and inventory:
        dsn=urlparse(os.environ.get("POSTGRES_DSN", ""))
        assert (dsn.hostname,dsn.username,dsn.path)==("127.0.0.1","bai_stage37","/bai_stage37_proof")
    elif backend!="sqlite":
        raise RuntimeError("isolated_loopback_owner_cost_fixture_required")
    if not runtime.name.startswith("businessaios-owner-cost-proof-") or not bundle.is_file() or Path(os.environ.get("DATA_DIR", "")).resolve()!=runtime/"data" or os.environ.get("BUSINESAIOS_ALLOW_NETWORK") not in {None,"0"}:
        raise RuntimeError("isolated_loopback_owner_cost_fixture_required")
    f=build_cost_proof_fixture();app=f.surface.http_app
    if inventory:
        seed_cost_inventory(f)
        @app.post("/__fixture__/void-inventory/{item}")
        def void_inventory(item: str):
            assert item in {"a-inventory-001","z-tail-extra"}
            f.registry.void(**f.scope,expense_id=item,idempotency_key="fixture-void-"+item)
            return {"synthetic":True}
    @app.get("/")
    def page():
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')
    @app.get("/bundle.js")
    def javascript(): return FileResponse(bundle,media_type="application/javascript")
    @app.get("/styles.css")
    def stylesheet(): return FileResponse(runtime/"styles.css",media_type="text/css")
    @app.get("/__fixture__/scope")
    def scope(): return {"owner":{**f.scope,"key":f.headers["x-api-key"]},"other":{"tenant_id":f.scope["tenant_id"],"business_id":"foreign","key":f.foreign["x-api-key"]},"order_id":f.order.order_id,"existing_expense_id":f.existing.expense_id}
    @app.post("/__fixture__/reverse")
    def reverse(): f.reversed_ids.add(f.order.order_id);return {"synthetic":True}
    @app.get("/__fixture__/counts")
    def counts(): return {"calls":f.calls,"expenses":len(f.registry.list_for_business(**f.scope))}
    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]),log_level="warning",ssl_certfile=str(runtime/"cert.pem"),ssl_keyfile=str(runtime/"key.pem"))


if __name__=="__main__": main()
