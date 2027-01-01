"""Native owner selection -> canonical durable booking -> signed Web owner readback."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_native_booking_catalog_signed_journey(tmp_path, backend):
    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
           "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
           "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_ALLOW_NETWORK":"0",
           "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-booking-proof",
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),"BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1",
           "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED":"1","PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if backend == "postgres":
        dsn = os.getenv("BAI_TEST_STAGE49_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage49 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage49", "/bai_stage49_proof")
        from runtime.platform.postgres_migration_runner import apply_postgres_migrations
        apply_postgres_migrations(dsn)
        env.update(STORAGE_BACKEND="postgres",DATABASE_URL=dsn,POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=100)
    assert result.returncode == 0,result.stdout+result.stderr
    assert "NATIVE_BOOKING_CATALOG_SIGNED_OWNER_OK" in result.stdout


def _run():
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from uuid import uuid4
    from zoneinfo import ZoneInfo

    from fastapi.testclient import TestClient

    from application.business_flows import catalog
    from application.business_flows.projection import flow_rows
    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary

    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"proof-claims.sqlite")
    org = OrganizationRegistry(event_store=store,idempotency_store=claims)
    tenant, actor = "tenant-stage49-"+uuid4().hex, "owner-stage49"
    for business in ("own","other"):
        org.create(tenant_id=tenant,business_id=business,organization_id=business,name=business,idempotency_key=business)
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"root",
                            "payload":{"business_id":business,"target_user_id":actor,"role":"owner","enabled":True}})
    def facts(business, kind):
        return [p for _,p in flow_rows(store,tenant_id=tenant,business_id=business,event_type=kind,strict=True)]
    def add(business, title):
        fact = catalog.create_offering(catalog.replay(facts(business,"business_admin@v1")),f"individual | {title}")
        store.append_event({"tenant_id":tenant,"event_type":"business_admin@v1","user_id":actor,
                            "payload":{**fact,"tenant_id":tenant,"business_id":business}})
        return fact["offering_id"]
    for i in range(10):
        offering = add("own",f"Service {i:02d}")
    add("other","Service 09")
    sent = []
    def track(**kw):
        store.append_event({"tenant_id":tenant,"event_type":kw["event_type"],"user_id":kw["user_id"],"payload":kw["payload"]})
        return {"ok":True}
    def send(**kw):
        sent.append(kw)
        assert not kw.get("track_event_type")  # acknowledgement comes after durable readback
        return {"ok":True,"router_evidence":{"source":"line","message_id":len(sent)}}
    effects = SimpleNamespace(track_event=track,send_message=send)
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    date = now+timedelta(days=2)
    def screen(callback,business="own"):
        env=SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex,correlation_id=uuid4().hex))
        result=handle_business_ops_summary({"tenant_id":tenant,"business_id":business,"user_id":actor,"op":"cockpit",
            "channel":"line","provider_account_id":"fixture-line","conversation_ref":actor,"arg":callback},effects,env,
            event_store=store,now_ms=int(now.timestamp()*1000))
        assert result["ok"],result
        msg=sent[-1]
        return msg["text"],[b for row in (msg.get("reply_markup") or {}).get("inline_keyboard",[]) for b in row]
    _, page1=screen("cpm:bk-open")
    assert "cpm:bk-open:1" in [b["callback_data"] for b in page1]
    _, page2=screen("cpm:bk-open:1")
    selection=next(b["callback_data"] for b in page2 if "Service 09" in b["text"])
    assert "неактуальна" in screen(selection,"other")[0]
    ref=selection.rsplit(":",1)[1]
    assert "Service 09" in screen(selection)[0]
    stamp=f"{date:%Y%m%d}1030"
    _, durations=screen(f"cpm:bk-dur:{ref}:{stamp}")
    create=f"cpm:bk-new:{ref}-{stamp}:60"
    assert create in [b["callback_data"] for b in durations]
    assert "Свободное время добавлено" in screen(create)[0]
    assert "уже добавлено" in screen(create)[0]
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-booking-proof"))
    owner={"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id="own",subject=actor)[1]}
    other={"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id="other",subject=actor)[1]}
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        url="/business-workspace/commercial/services"
        response=client.get(url,headers=owner)
        assert response.status_code==200,response.text
        data=response.json()
        assert data["business_id"]=="own" and data["offers_total"]==10 and data["slots_total"]==1
        (slot,)=data["slots"]
        assert slot["title"]=="Service 09" and slot["offering_id"]==offering and slot["status"]=="open"
        response=client.get(url,headers=other)
        assert response.status_code==200 and response.json()["slots_total"]==0,response.text
    print("NATIVE_BOOKING_CATALOG_SIGNED_OWNER_OK")


if __name__=="__main__":
    _run()
