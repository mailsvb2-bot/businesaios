"""Actual signed worker opens, edits, moves and closes canonical free slots, without send."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_owner_booking_web_worker(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env={**_clean_test_environment(),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
         "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
         "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent","BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
         "API_CONTROL_PLANE_API_KEY_PEPPER":"booking-proof-pepper","BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
         "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
         "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED":"1",
         "BUSINESAIOS_ALLOW_NETWORK":"0","PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    run=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=140)
    assert run.returncode==0,run.stdout+run.stderr
    assert "OWNER_BOOKING_WEB_VERIFIED" in run.stdout


def _run():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from fastapi.testclient import TestClient

    from application.business_flows import bookings as bk
    from application.business_flows.projection import flow_rows
    from application.organization.registry import OrganizationRegistry, set_business_timezone
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore

    original_run=subprocess.run
    def diagnose(*args,**kwargs):
        try:return original_run(*args,**kwargs)
        except subprocess.CalledProcessError as exc:
            print("worker failure",exc.stderr,exc.stdout,flush=True)
            raise
    subprocess.run=diagnose
    surface=build_platform_boot_surface();store=surface.dependency_container.canonical_business_event_store()
    org=OrganizationRegistry(event_store=store,idempotency_store=SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"claims.sqlite"))
    tenant,business,actor="tenant-a","business-a","owner"
    for bid in (business,"foreign"):
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid,timezone_name="Europe/Berlin")
    def fact(kind,body,who=actor,bid=business,at=None):
        store.append_event({"tenant_id":tenant,"event_type":kind,"user_id":who,"timestamp_ms":at or int(time.time()*1000),"payload":{"business_id":bid,**body}})
    def grant(who,bid,enabled):fact("admin_role_set",{"target_user_id":who,"role":"owner","enabled":enabled},bid=bid)
    grant(actor,business,True);grant("other",business,True);grant(actor,"foreign",True)
    fact("business_admin@v1",{"step":"offering_created","offering_id":"off-a","format":"individual","title":"Fixture service","description":"Example"})
    fact("business_admin@v1",{"step":"offering_created","offering_id":"off-foreign","format":"individual","title":"Foreign","description":""},bid="foreign")
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="booking-proof-pepper"))
    def session(who,bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=who)[1]}
    owner,other,foreign=session(actor,business),session("other",business),session(actor,"foreign")
    future=datetime.now(ZoneInfo("Europe/Berlin"))+timedelta(days=3)
    start=future.strftime("%Y-%m-%d %H:%M")
    moved=(future+timedelta(days=1,minutes=17)).strftime("%Y-%m-%d %H:%M")
    expected_ms=int(datetime.strptime(start,"%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Europe/Berlin")).timestamp()*1000)
    with TestClient(surface.http_app,base_url="https://testserver") as api:
        base="/business-workspace/commercial/services"
        def view(headers=owner):
            response=api.get(base,headers=headers)
            assert response.status_code==200,response.text
            return response.json()
        def submit(key,op,arg,h=owner,who=actor,bid=business):
            return api.post("/actions/execute",json={"action_type":"bookings@v1","payload":{"tenant_id":tenant,"business_id":bid,
                 "user_id":who,"channel":"web","op":op,"arg":json.dumps({"timezone":"Europe/Berlin",**arg})}},
                headers={**h,"x-action-id":key,"x-idempotency-key":key})
        assert view()["booking_time_zone"]=="Europe/Berlin" and view()["slots"]==[] and view()["reminder_review"]==[]
        arg={"offering_id":"off-a","offering_title":"Fixture service","local_start":start,"duration_min":60}
        assert submit("foreign-offer","add_slot",{**arg,"offering_id":"off-foreign"}).json()["status"]=="blocked"
        assert submit("wrong-zone","add_slot",{**arg,"timezone":"Europe/Moscow"}).json()["status"]=="blocked"
        opened=submit("open","add_slot",arg)
        assert opened.json()["status"]=="verified",opened.text
        slot=view()["slots"][0]
        assert slot["starts_at_ms"]==expected_ms and slot["offering_id"]=="off-a" and slot["status"]=="open"
        assert opened.json()["details"]["booking_result"]["slot"]==slot
        assert submit("open","add_slot",arg).json()==opened.json()
        assert submit("open","add_slot",arg,other,"other").json()["status"]=="blocked"
        assert submit("open","add_slot",{**arg,"duration_min":45}).json()["status"]=="blocked"
        assert not view(foreign)["slots"]
        edited=submit("edit","edit_slot",{"slot":slot,"duration_min":45})
        assert edited.json()["status"]=="verified",edited.text
        edited_slot=view()["slots"][0];assert edited_slot["duration_min"]==45
        assert submit("stale","close_slot",{"slot":slot}).json()["status"]=="blocked"
        rescheduled=submit("move","reschedule_slot",{"slot":edited_slot,"local_start":moved})
        assert rescheduled.json()["status"]=="verified",rescheduled.text
        new=view()["slots"][0];assert new["revision"]==1 and new["id"]==slot["id"] and new["duration_min"]==45
        assert submit("open","add_slot",arg).json()["status"]=="unverified"
        # Native customer uses the same canonical slot projection.
        rows=[p for _,p in flow_rows(store,tenant_id=tenant,event_type="bookings@v1",business_id=business,strict=True)]
        slots=bk.replay(rows)
        claim=bk.book(slots,slots[new["id"]],customer_id="123",now_ms=int(time.time()*1000))
        fact("bookings@v1",claim,who="123")
        assert submit("booked-close","close_slot",{"slot":new}).json()["status"]=="blocked"
        booked_view = view()
        assert booked_view["slots"][0]["status"]=="booked"
        [reminder] = booked_view["reminder_review"]
        assert reminder["slot_id"]==new["id"] and reminder["revision"]==booked_view["slots"][0]["revision"]
        assert reminder["channel"]=="telegram" and reminder["route_available"] is True
        assert {o["status"] for o in reminder["offsets"]}=={"future"}
        assert "customer_id" not in str(reminder) and "recipient" not in str(reminder)
        assert not view(foreign)["reminder_review"]
        # Another open slot can be closed; no customer/notification effect.
        second=submit("open2","add_slot",{**arg,"local_start":(future+timedelta(days=2)).strftime("%Y-%m-%d %H:%M")})
        assert second.json()["status"]=="verified",second.text
        open_slot=next(row for row in view()["slots"] if row["status"]=="open")
        closed=submit("close","close_slot",{"slot":open_slot})
        assert closed.json()["status"]=="verified",closed.text
        assert len(view()["slots"])==1 and view()["slots"][0]["status"]=="booked"
        assert submit("close","close_slot",{"slot":open_slot}).json()==closed.json()
        assert submit("close","close_slot",{"slot":open_slot},foreign,bid="foreign").json()["status"]=="blocked"
        set_business_timezone(org,tenant_id=tenant,business_id=business,timezone_name="Europe/Moscow",idempotency_key="tz-change",event_metadata={"actor_id":actor})
        assert submit("old-tz","add_slot",arg).json()["status"]=="blocked"
        grant(actor,business,False)
        assert submit("close","close_slot",{"slot":open_slot}).status_code==403
        assert api.get(base,headers=owner).status_code==403
    print("OWNER_BOOKING_WEB_VERIFIED")


if __name__=="__main__":
    _run()
