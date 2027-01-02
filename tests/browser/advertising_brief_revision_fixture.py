"""Isolated ordinary owner advertising preview through signed canonical HTTP."""
import os
import base64
import sys
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from tests.api.test_crm_owner_work_journey import build_crm_fixture


def main():
    runtime = Path(sys.argv[1]).resolve()
    assert runtime.name.startswith("bai-advertising-brief-revision-proof-")
    assert Path(os.environ["DATA_DIR"]).resolve() == runtime / "data"
    f = build_crm_fixture()
    # Synthetic canonical receipt only: no generator submission, provider
    # read, publication, billing or campaign operation leaves this fixture.
    from application.business_flows import visual_creatives as vc
    receipt, prepared = vc.gen_prepare(vc.GenLedger(), f.actor, request_text="Approved synthetic image",
        brand_context="", country_code="RU", provider_payload_json='{"kind":"image"}',
        now_ms=1000, business_id=f.business)
    ledger = vc.gen_replay(prepared)
    _, begin = vc.gen_begin_submission(ledger, f.actor, receipt.id, now_ms=2000)
    ledger = vc.gen_replay(begin, into=ledger)
    _, complete = vc.gen_remember_job(ledger, f.actor, receipt.id, source_job_id="fixture-image",
        provider_status="succeeded", provider_error_code="", now_ms=3000)
    f.store.append_event({"tenant_id":f.tenant,"event_type":"event_series@v1","user_id":f.actor,
        "timestamp_ms":4000,"payload":{"step":"batch","business_id":f.business,"facts":prepared+begin+complete}})
    raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR80AAAAASUVORK5CYII=")
    # Use the real canonical router's existing asset-reader port, with an
    # isolated local fixture reader. The runtime import firewall stays intact.
    from fastapi import APIRouter, FastAPI
    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    def read_asset(*,job_id,tenant_id):
        assert (job_id,tenant_id)==("fixture-image",f.tenant)
        return raw,"image/png"
    auth=AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=f.keys),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=runtime/"fixture-audit.jsonl").api_surface_guard)
    app,router=FastAPI(),APIRouter()
    register_business_workspace_commercial_routes(router=router,auth_bundle=auth,purchases=None,
        event_store=f.store,visual_asset_reader=read_asset)
    app.include_router(router)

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
        return {"owner": {"key": f.owner["x-api-key"], "tenant_id": f.tenant, "business_id": f.business, "receipt_id": receipt.id},
                "foreign": {"key": f.foreign["x-api-key"], "tenant_id": f.tenant, "business_id": "foreign"}}

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning",
                ssl_certfile=str(runtime / "cert.pem"), ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
