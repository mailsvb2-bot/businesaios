"""Actual canonical API and synthetic interrupted offering invoices over loopback TLS."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse

from application.business_flows import admin, catalog
from application.commerce.phase18_commercial_order import priced_business_offering
from application.organization.registry import OrganizationRegistry
from bootstrap.platform_boot_surface import build_platform_boot_surface
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime import executor_api_support
from tests.integration.api.test_phase18_commercial_context_journey import _build


def main():
    runtime=Path(sys.argv[1]).resolve();bundle=runtime/"bundle.js"
    if not runtime.name.startswith("businessaios-offering-recovery-proof-") or not bundle.is_file() or Path(os.environ.get("DATA_DIR","")).resolve()!=runtime/"data" or os.environ.get("STORAGE_BACKEND")!="sqlite":
        raise RuntimeError("isolated_loopback_offering_recovery_fixture_required")
    assert not os.getenv("POSTGRES_DSN") and os.getenv("BUSINESAIOS_ALLOW_NETWORK")=="0"
    composition=[]
    build=executor_api_support.build_canonical_program_commerce
    def commerce(**kw):
        result=build(**kw);composition.append(result);return result
    with patch.object(executor_api_support,"build_canonical_program_commerce",commerce): surface=build_platform_boot_surface()
    store=surface.dependency_container.canonical_business_event_store()
    claims=SQLiteIdempotencyStore(runtime/"claims.sqlite")
    org=OrganizationRegistry(event_store=store,idempotency_store=claims)
    actor="owner"
    for business in ("business-a","foreign"):
        org.create(tenant_id="tenant-a",business_id=business,organization_id=business,idempotency_key=business)
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":actor,"role":"owner","business_id":business,"enabled":True}})
    _,purchases,checkout,settlement,paid_access=composition[-1]
    assert checkout is settlement is paid_access is None
    with patch("tests.integration.api.test_phase18_commercial_context_journey.InMemorySecretVault",return_value=purchases.customers._pii):
        ctx=_build(store,verified_ingress=True)
    scope=ctx["scope"];lead=ctx["lead"];facts=[];orders={}
    def track(fact):
        facts.append(fact)
        store.append_event({"tenant_id":scope["tenant_id"],"event_type":"business_admin@v1","user_id":actor,"payload":{**fact,"business_id":scope["business_id"]}})
    def crash(**_): raise RuntimeError("fixture_invoice_interrupted")
    for label,op,minor in (("Комплект материалов","create",280000),("Выездная услуга","issue",320000)):
        fact=catalog.create_offering(catalog.replay(facts),"individual | "+label+" | Условия")
        track(fact);track(admin.set_price(admin.replay(facts),f"{label} | {minor//100} RUB"))
        quote=priced_business_offering(facts,**scope,offering_id=fact["offering_id"])
        try:
            with patch.object(purchases.invoices,op,crash):
                purchases.prepare_purchase(**scope,lead_id=lead.lead_id,customer_id=lead.customer_id,
                    offering_id=fact["offering_id"],offer_fingerprint=quote["fingerprint"],idempotency_key="browser-interruption-"+op)
        except RuntimeError as exc:
            assert str(exc)=="fixture_invoice_interrupted"
        else: raise AssertionError("expected interrupted invoice")
        oid,_=purchases._ids(scope["tenant_id"],scope["business_id"],"browser-interruption-"+op)
        orders[op]={"order_id":oid,"amount_minor":minor,"title":label}
        track(admin.set_price(admin.replay(facts),f"{label} | 9999 RUB"))
    direction=catalog.create_direction(catalog.replay(facts),"Направление для актуальной цены");track(direction)
    target=catalog.create_offering(catalog.replay(facts),"individual | Услуга с версией | Условия | "+direction["direction_id"])
    track(target);track(admin.set_price(admin.replay(facts),"Услуга с версией | 1500 RUB"))
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-offering-recovery-proof"))
    owner=keys.issue_owner_session(**scope,subject=actor)[1]
    foreign=keys.issue_owner_session(tenant_id=scope["tenant_id"],business_id="foreign",subject=actor)[1]
    app=surface.http_app
    @app.get("/")
    def page(): return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')
    @app.get("/bundle.js")
    def javascript(): return FileResponse(bundle,media_type="application/javascript")
    @app.get("/styles.css")
    def stylesheet(): return FileResponse(runtime/"styles.css",media_type="text/css")
    @app.get("/__fixture__/scope")
    def read_scope(): return {"owner":{**scope,"key":owner},"other":{"tenant_id":scope["tenant_id"],"business_id":"foreign","key":foreign},"orders":orders,"quote_target":{"offering_id":target["offering_id"],"lead_id":lead.lead_id}}
    @app.post("/__fixture__/quote-change/{phase}")
    def quote_change(phase: str):
        if phase in {"archive","restore"}:
            track(catalog.archive(catalog.replay(facts),direction["direction_id"],restore=phase=="restore"))
        elif phase=="price-aba":
            for value in (1600,1500): track(admin.set_price(admin.replay(facts),f"Услуга с версией | {value} RUB"))
        else: raise ValueError("unsupported isolated quote change")
        return {"ok":True}
    @app.get("/__fixture__/counts")
    def counts(): return {"orders":len(purchases.orders.list_for_business(**scope)),"invoices":len(purchases.invoices.list_for_business(**scope))}
    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[2]),log_level="warning",ssl_certfile=str(runtime/"cert.pem"),ssl_keyfile=str(runtime/"key.pem"))


if __name__=="__main__": main()
