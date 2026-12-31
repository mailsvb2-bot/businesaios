"""Actual signed worker edits canonical publication calendar without external send."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_owner_publication_web_worker(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env={**_clean_test_environment(tmp_path),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
         "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
         "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent","BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
         "API_CONTROL_PLANE_API_KEY_PEPPER":"publication-proof-pepper","BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
         "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
         "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED":"1",
         "BUSINESAIOS_ALLOW_NETWORK":"0","PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    run=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=180)
    assert run.returncode==0,run.stdout+run.stderr
    assert "OWNER_PUBLICATION_WEB_VERIFIED" in run.stdout


def _run():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry, set_business_timezone
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from governance.rbac_contract import RoleId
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
    key_store=PersistentApiKeyStore(pepper="publication-proof-pepper")
    keys=ApiKeyPolicy(store=key_store)
    service={"x-api-key":key_store.issue(tenant_id=tenant,subject=actor,actor_id=actor,roles=(RoleId.OWNER,),scopes=("provider_control_plane",),metadata={"business_id":business,"principal_kind":"service"})[1]}
    def session(who,bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=who)[1]}
    owner,other,foreign=session(actor,business),session("other",business),session(actor,"foreign")
    future=datetime.now(ZoneInfo("Europe/Berlin"))+timedelta(days=3)
    start=future.strftime("%Y-%m-%d %H:%M"); moved=(future+timedelta(days=1,minutes=17)).strftime("%Y-%m-%d %H:%M")
    expected_ms=int(datetime.strptime(start,"%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Europe/Berlin")).timestamp()*1000)
    with TestClient(surface.http_app,base_url="https://testserver") as api:
        base="/business-workspace/publications"
        def view(headers=owner):
            response=api.get(base,headers=headers)
            assert response.status_code==200,response.text
            return response.json()
        def submit(key,op,arg,h=owner,who=actor,bid=business):
            return api.post("/actions/execute",json={"action_type":"business_admin@v1","payload":{"tenant_id":tenant,"business_id":bid,
                 "user_id":who,"channel":"web","op":op,"arg":json.dumps({"timezone":"Europe/Berlin",**arg})}},
                headers={**h,"x-action-id":key,"x-idempotency-key":key})
        def receipt(r):
            assert r.json()["status"]=="verified",r.text
            result=r.json()["details"]["publication_result"]
            assert result["external_publication_verified"] is False
            return result["publication"]
        assert view()["business_timezone"]=="Europe/Berlin" and view()["publications"]==[] and view()["read_only"] is False
        arg={"channel":"vk","title":"Local fixture post","body":"Content only"}
        assert view(service)["read_only"] is True
        assert submit("service","post_add",arg,service).status_code==403
        assert submit("wrong-tz","post_add",{**arg,"timezone":"Europe/Moscow"}).json()["status"]=="blocked"
        added=submit("add","post_add",arg);pub=receipt(added);assert pub["status"]=="draft" and pub["revision"]==1 and pub==view()["publications"][0]
        assert submit("add","post_add",arg).json()==added.json()
        assert submit("add","post_add",arg,other,"other").json()["status"]=="blocked"
        assert submit("add","post_add",{**arg,"title":"changed"}).json()["status"]=="blocked"
        assert not view(foreign)["publications"]
        coords={"pub_id":pub["pub_id"],"revision":1}
        assert submit("foreign","post_schedule",{**coords,"local_start":start},foreign,bid="foreign").json()["status"]=="blocked"
        scheduled=receipt(submit("schedule","post_schedule",{**coords,"local_start":start}));assert scheduled["scheduled_ms"]==expected_ms and scheduled["revision"]==2
        assert submit("stale","post_cancel",coords).json()["status"]=="blocked"
        moved_pub=receipt(submit("move","post_schedule",{**coords,"revision":2,"local_start":moved}));assert moved_pub["revision"]==3 and moved_pub["scheduled_ms"]!=expected_ms
        draft=receipt(submit("unschedule","post_unschedule",{**coords,"revision":3}));assert draft["revision"]==4 and draft["scheduled_ms"] is None
        assert submit("add","post_add",arg).json()["status"]=="unverified"
        assert submit("unconfirmed","post_publish",{**coords,"revision":4}).status_code==403
        marked=receipt(submit("mark","post_publish",{**coords,"revision":4,"confirmed_manual_publication":True}));assert marked["status"]=="published" and marked["revision"]==5
        retired=receipt(submit("retire","post_retire",{**coords,"revision":5}));assert retired["status"]=="retired"
        second=receipt(submit("add2","post_add",{**arg,"title":"Second"}));c2={"pub_id":second["pub_id"],"revision":1}
        receipt(submit("schedule2","post_schedule",{**c2,"local_start":start}));cancelled=receipt(submit("cancel","post_cancel",{**c2,"revision":2}));assert cancelled["status"]=="cancelled"
        set_business_timezone(org,tenant_id=tenant,business_id=business,timezone_name="Europe/Moscow",idempotency_key="tz-change",event_metadata={"actor_id":actor})
        assert submit("old-tz","post_add",arg).json()["status"]=="blocked"
        grant(actor,business,False)
        assert submit("cancel","post_cancel",{**c2,"revision":2}).status_code==403
        assert api.get(base,headers=owner).status_code==403
    print("OWNER_PUBLICATION_WEB_VERIFIED")


if __name__=="__main__":
    _run()
