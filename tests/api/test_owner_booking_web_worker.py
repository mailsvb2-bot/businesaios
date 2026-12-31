"""Actual signed worker opens, edits, moves and closes canonical free slots, without send."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_owner_booking_web_worker(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env={**_clean_test_environment(tmp_path),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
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
        # The owner may navigate catalog and schedule beyond the first 50, independently.
        for i in range(52):
            oid, sid, title = f"tail-offer-{i:02}", f"tail-slot-{i:02}", f"Z Service {i:02}"
            fact("business_admin@v1", {"step":"offering_created","offering_id":oid,"format":"individual","title":title,"description":"Synthetic"})
            fact("bookings@v1", {"step":"slot_opened","slot_id":sid,"offering_id":oid,"title":title,
                "starts_at_ms":int((future+timedelta(days=10,hours=i)).timestamp()*1000),"duration_min":60})
        fact("bookings@v1", {"step":"booked","slot_id":"tail-slot-50","customer_id":"987","revision":1},who="987")
        def page(query="", headers=owner):
            result=api.get(base+query,headers=headers)
            assert result.status_code==200,result.text
            return result.json()
        first_page=page()
        tail=page("?offer_page=1&slot_page=1")
        assert first_page["offers_total"]==tail["offers_total"]==53 and first_page["slots_total"]==tail["slots_total"]==53
        assert tail["offer_page"]==tail["slot_page"]==1 and first_page["view_revision"]==tail["view_revision"]
        assert [o["id"] for o in tail["offerings"]]==[f"tail-offer-{i:02}" for i in range(49,52)]
        assert [s["id"] for s in tail["slots"]]==[f"tail-slot-{i:02}" for i in range(49,52)]
        assert [o["id"] for o in page("?offer_page=1")["offerings"]]==[o["id"] for o in tail["offerings"]]
        assert page("?offer_page=1")["slots"]==first_page["slots"] and page("?slot_page=1")["offerings"]==first_page["offerings"]
        assert [r["slot_id"] for r in tail["reminder_review"]]==["tail-slot-50"]
        assert {o["status"] for o in tail["reminder_review"][0]["offsets"]}=={"future"}
        assert page("?slot_id=tail-slot-50",headers=foreign)["slot_readback"] is None
        assert api.get(base+"?slot_page=-1",headers=owner).status_code==422
        assert api.get(base+"?offer_page=10001",headers=owner).status_code==422
        assert not page("?offer_page=2&slot_page=2")["offerings"] and not page("?offer_page=2&slot_page=2")["slots"]
        # Open time from a tail offering via the canonical existing signed worker.
        tail_arg={"offering_id":"tail-offer-51","offering_title":"Z Service 51",
            "local_start":(future+timedelta(days=20)).strftime("%Y-%m-%d %H:%M"),"duration_min":60}
        tail_open=submit("tail-create","add_slot",tail_arg)
        assert tail_open.json()["status"]=="verified",tail_open.text
        tail_opened=tail_open.json()["details"]["booking_result"]["slot"]
        assert page("?slot_id="+tail_opened["id"])["slot_readback"]==tail_opened
        assert submit("tail-create","add_slot",tail_arg).json()==tail_open.json()
        assert page()["slots_total"]==54 and page()["view_revision"]!=tail["view_revision"]
        # A move/close may leave the current page; read exact canonical receipt, not list absence.
        target=tail["slots"][0]
        edit_tail=submit("tail-edit","edit_slot",{"slot":target,"duration_min":45})
        assert edit_tail.json()["status"]=="verified",edit_tail.text
        new_tail=edit_tail.json()["details"]["booking_result"]["slot"]
        move_tail=submit("tail-move","reschedule_slot",{"slot":new_tail,"local_start":(future+timedelta(days=21)).strftime("%Y-%m-%d %H:%M")})
        assert move_tail.json()["status"]=="verified",move_tail.text
        moved_tail=move_tail.json()["details"]["booking_result"]["slot"]
        close_tail=submit("tail-close","close_slot",{"slot":moved_tail})
        assert close_tail.json()["status"]=="verified",close_tail.text
        closed_tail=close_tail.json()["details"]["booking_result"]["slot"]
        assert closed_tail["status"]=="closed" and page("?slot_id="+closed_tail["id"])["slot_readback"]==closed_tail
        assert page()["slots_total"]==53 and page("?slot_id="+closed_tail["id"],headers=foreign)["slot_readback"] is None
        set_business_timezone(org,tenant_id=tenant,business_id=business,timezone_name="Europe/Moscow",idempotency_key="tz-change",event_metadata={"actor_id":actor})
        assert submit("old-tz","add_slot",arg).json()["status"]=="blocked"
        grant(actor,business,False)
        assert submit("close","close_slot",{"slot":open_slot}).status_code==403
        assert api.get(base,headers=owner).status_code==403
    print("OWNER_BOOKING_WEB_VERIFIED")


if __name__=="__main__":
    _run()
