"""Synthetic signed isolated full-boot service operations fixture; no live data."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.business_flows import bookings
from application.business_flows.projection import flow_rows
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore


def main():
    runtime = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    if (not runtime.name.startswith("businessaios-service-page-proof-")
            or Path(os.environ.get("DATA_DIR", "")).resolve() != runtime / "data"
            or os.environ.get("RUN_MODE") != "demo"
            or os.environ.get("BUSINESAIOS_ALLOW_NETWORK") != "0" or not (runtime / "bundle.js").is_file()):
        raise RuntimeError("isolated_loopback_service_fixture_required")
    backend = os.environ.get("STORAGE_BACKEND")
    if backend == "postgres":
        dsn = urlparse(os.environ.get("POSTGRES_DSN", ""))
        if (dsn.hostname, dsn.username) != ("127.0.0.1", "bai_service") or dsn.path not in ("/bai_service_proof", "/bai_service_proof_mobile"):
            raise RuntimeError("isolated_loopback_postgres_fixture_required")
    elif backend != "sqlite":
        raise RuntimeError("isolated_service_storage_required")
    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    if type(store).__name__ != ("PostgresEventStore" if backend == "postgres" else "SqliteEventStore"):
        raise RuntimeError("unexpected_service_fixture_store")
    app = surface.http_app
    tenant, business, actor = "tenant-a", "business-a", "owner"
    registry = OrganizationRegistry(event_store=store,idempotency_store=SQLiteIdempotencyStore(runtime / "data" / "claims.sqlite"))
    for bid in (business,"foreign"):
        registry.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid,timezone_name="Europe/Berlin")
    now = int(time.time()*1000)
    def fact(kind,body,who=actor,bid=business):
        store.append_event({"tenant_id":tenant,"event_type":kind,"user_id":who,"timestamp_ms":now,"payload":{"business_id":bid,**body}})
    for bid in (business,"foreign"):
        fact("admin_role_set",{"target_user_id":actor,"role":"owner","enabled":True},bid=bid)
    for i in range(53):
        oid,sid,title=f"offer-{i:02}",f"slot-{i:02}",f"Service {i:02}"
        fact("business_admin@v1",{"step":"offering_created","offering_id":oid,"format":"individual","title":title,"description":"Synthetic"})
        fact("bookings@v1",{"step":"slot_opened","slot_id":sid,"offering_id":oid,"title":title,"starts_at_ms":now+(10*24+i)*3600000,"duration_min":60})
    fact("bookings@v1",{"step":"booked","slot_id":"slot-51","customer_id":"987","revision":1},who="987")
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="booking-proof-pepper"))
    config={name:{"tenant_id":tenant,"business_id":bid,"key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=actor)[1]} for name,bid in (("owner",business),("foreign","foreign"))}

    @app.get("/__fixture__/scope")
    def scope(): return config

    @app.get("/__fixture__/service")
    def page(): return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')

    @app.get("/bundle.js")
    def bundle(): return FileResponse(runtime / "bundle.js",media_type="application/javascript")

    @app.get("/styles.css")
    def style(): return FileResponse(runtime / "styles.css",media_type="text/css")

    @app.get("/__fixture__/counts")
    def counts():
        values={bid:bookings.replay([p for _,p in flow_rows(store,tenant_id=tenant,business_id=bid,event_type="bookings@v1",strict=True)]) for bid in (business,"foreign")}
        return {bid:len(rows) for bid,rows in values.items()}

    @app.post("/__fixture__/change")
    def change():
        fact("business_admin@v1",{"step":"offering_created","offering_id":"new-offer","format":"individual","title":"Changed offering","description":"Synthetic"})
        return {"changed":True}

    uvicorn.run(app,host="127.0.0.1",port=port,log_level="warning",ssl_certfile=str(runtime / "cert.pem"),ssl_keyfile=str(runtime / "key.pem"))


if __name__ == "__main__":
    main()
