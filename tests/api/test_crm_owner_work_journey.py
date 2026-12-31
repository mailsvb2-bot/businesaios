"""Actual signed CRM take, assignment and private-safe note writes, scoped readback."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest


@pytest.mark.parametrize("scenario", ["assignment", "owner_note", "next_action", "note_history"])
def test_crm_owner_work_journey(tmp_path, scenario):
    _run_proof_subprocess(tmp_path, scenario)


def test_crm_note_history_postgres(tmp_path):
    dsn=os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
    scope=urlparse(dsn)
    assert (scope.hostname,scope.username,scope.path)==("127.0.0.1","bai_stage37","/bai_stage37_proof")
    _run_proof_subprocess(tmp_path,"note_history",dsn)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_crm_overdue_queue_signed_journey(tmp_path, backend):
    dsn = os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN") if backend == "postgres" else None
    if backend == "postgres":
        if not dsn:
            pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
        scope = urlparse(dsn)
        assert (scope.hostname, scope.username, scope.path) == ("127.0.0.1", "bai_stage37", "/bai_stage37_proof")
    _run_proof_subprocess(tmp_path, "overdue_queue", dsn)


def _run_proof_subprocess(tmp_path, scenario, dsn=None):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment
    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
        "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
        "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_ALLOW_NETWORK":"0",
        "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper",
        "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),"BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),
        "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),"BAI_LEAD_WORK_ENABLED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED":"1",
        "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if dsn:
        env.update(STORAGE_BACKEND="postgres",POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable,__file__,scenario],env=env,capture_output=True,text=True,timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"CRM_OWNER_WORK_VERIFIED:{scenario}" in result.stdout


def build_crm_fixture():
    from types import SimpleNamespace

    from application.lead.registry import LeadRegistry
    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from crm.customer_registry import CustomerRegistry
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from governance.rbac_contract import RoleId
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.messaging.conversation_registry import ConversationRegistry
    from security.secret_vault import build_default_secret_vault

    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"work-claims.sqlite")
    org = OrganizationRegistry(event_store=store,idempotency_store=claims)
    customers = CustomerRegistry(event_store=store,idempotency_store=claims,pii_vault=build_default_secret_vault())
    conversations = ConversationRegistry(event_store=store,idempotency_store=claims,customer_registry=customers)
    leads = LeadRegistry(event_store=store,idempotency_store=claims)
    tenant,business,actor = "tenant-a","business-a","owner"
    scope = {"tenant_id":tenant,"business_id":business}
    def role(bid,enabled=True):
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin","timestamp_ms":int(time.time()*1000),
            "payload":{"business_id":bid,"target_user_id":actor,"role":"owner","enabled":enabled}})
    for bid in (business,"foreign"):
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid,timezone_name="Europe/Berlin")
        role(bid)
    def create(bid,lid,stage):
        sc={"tenant_id":tenant,"business_id":bid}
        customer=customers.ensure_customer_identity(**sc,channel="telegram",external_subject=lid).customer
        conv=conversations.ensure_ingress(**sc,customer_id=customer.customer_id,channel="telegram",route_ref="chat:"+lid,contact_id="msg:"+lid)
        return leads.create(**sc,lead_id=lid,idempotency_key=lid,customer_id=customer.customer_id,conversation_id=conv.conversation_id,
            channel="telegram",status=stage)
    lead=create(business,"lead-primary","qualified")
    create(business,"lead-unknown","lost")
    create("foreign","lead-other","lost")
    key_store=PersistentApiKeyStore(pepper="isolated-proof-pepper")
    keys=ApiKeyPolicy(store=key_store)
    def session(bid,who=actor):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=who)[1]}
    owner,foreign=session(business),session("foreign")
    other_actor="owner-two"
    store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin","timestamp_ms":int(time.time()*1000),"payload":{"business_id":business,"target_user_id":other_actor,"role":"owner","enabled":True}})
    other_owner=session(business,other_actor)
    service={"x-api-key":key_store.issue(tenant_id=tenant,subject=actor,actor_id=actor,roles=(RoleId.OWNER,),scopes=("provider_control_plane",),metadata={"business_id":business,"principal_kind":"service"})[1]}
    for uid,bid in (("current-staff",business),("foreign-staff","foreign"),("revoked-staff",business)):
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin","timestamp_ms":int(time.time()*1000),
            "payload":{"business_id":bid,"target_user_id":uid,"role":"operator","enabled":True}})
    store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin","timestamp_ms":int(time.time()*1000),
        "payload":{"business_id":business,"target_user_id":"revoked-staff","role":"operator","enabled":False}})
    return SimpleNamespace(**locals())


def seed_note_history(f):
    for i in range(25):
        f.leads.record_work(**f.scope,lead_id=f.lead.lead_id,actor_id=f.actor,idempotency_key="history-"+str(i),note=f"Owner observation {i:02d}")
    f.leads.record_work(**f.scope,lead_id=f.lead.lead_id,actor_id=f.actor,idempotency_key="historical-private",note="fixture@example.invalid")
    f.leads.record_work(tenant_id=f.tenant,business_id="foreign",lead_id="lead-other",actor_id=f.actor,idempotency_key="foreign-note",note="Foreign fixture observation")
    f.leads.record_work(**f.scope,lead_id="lead-unknown",actor_id=f.actor,idempotency_key="archived-note",note="Archived historical observation")
    f.leads.archive(**f.scope,lead_id="lead-unknown",idempotency_key="fixture-archive")


def seed_overdue_queue(f):
    for i in range(45):
        lid = f"due-{i:03d}"
        stage = "qualified" if i < 25 else "contacted"
        f.create(f.business, lid, stage)
        f.leads.record_work(**f.scope, lead_id=lid, actor_id=f.actor, idempotency_key="schedule-"+lid,
            next_contact_at_ms=1000+i, status=stage)
    f.create("foreign", "foreign-due", "qualified")
    f.leads.record_work(tenant_id=f.tenant,business_id="foreign",lead_id="foreign-due",actor_id=f.actor,
        idempotency_key="foreign-due-scheduled",next_contact_at_ms=1,status="qualified")


def verify_overdue_queue(f):
    from fastapi.testclient import TestClient

    seed_overdue_queue(f)
    base = "/business-workspace/commercial"
    url = base + "/funnel-metrics"
    with TestClient(f.surface.http_app, base_url="https://testserver") as client:
        def view(page=0, revision=None, auth=f.owner):
            query = {"overdue_page": page}
            if revision is not None:
                query["overdue_revision"] = revision
            r = client.get(url, params=query, headers=auth)
            assert r.status_code == 200, r.text
            return r.json()
        first = view()
        revision = first.get("overdue_review_page", {}).get("revision", "0"*64)
        second = view(1, revision)
        a = [row["lead_id"] for row in first["overdue_lead_review"]]
        b = [row["lead_id"] for row in second["overdue_lead_review"]]
        assert not set(a) & set(b), "second overdue page repeats first twenty canonical leads"
        third = view(2, revision)
        c = [row["lead_id"] for row in third["overdue_lead_review"]]
        assert a+b+c == [f"due-{i:03d}" for i in range(45)]
        assert [x["overdue_review_page"]["page"] for x in (first,second,third)] == [0,1,2]
        assert all(x["overdue_review_page"]["total"] == 45 and x["overdue_review_page"]["revision"] == revision for x in (first,second,third))
        assert first["overdue_followup_by_stage"] == {"qualified":25,"contacted":20}
        assert all(row["review_only"] is True and row["outreach_authorized"] is False for m in (first,second,third) for row in m["overdue_lead_review"])
        assert [row["lead_id"] for row in view(auth=f.foreign)["overdue_lead_review"]] == ["foreign-due"]
        assert client.get(url,params={"overdue_page":1,"overdue_revision":revision},headers=f.foreign).status_code == 409
        assert client.get(url,params={"overdue_page":1},headers=f.owner).status_code == 422
        assert client.get(url,params={"overdue_page":9,"overdue_revision":revision},headers=f.owner).status_code == 409
        lid = c[-1]
        assert client.get(base+"/leads/"+lid+"/context",headers=f.owner).status_code == 200
        assert client.get(base+"/leads/"+lid+"/context",headers=f.foreign).status_code == 404
        before = f.leads.get(**f.scope, lead_id=lid)
        command = {"action_type":"sales_pipeline@v1","payload":{**f.scope,"user_id":f.actor,"channel":"web","op":"crm_next",
            "arg":json.dumps({"lead_id":lid,"expected_updated_at_ms":before.updated_at_ms,"next_contact_at_ms":int(time.time()*1000)+3600000})}}
        signed = {**f.owner,"x-action-id":"owner-overdue-reschedule","x-idempotency-key":"owner-overdue-reschedule"}
        moved = client.post("/actions/execute",headers=signed,json=command)
        assert moved.status_code == 200 and moved.json()["status"] == "verified", moved.text
        assert client.post("/actions/execute",headers=signed,json=command).json() == moved.json()
        assert client.get(url,params={"overdue_page":2,"overdue_revision":revision},headers=f.owner).status_code == 409
        refreshed = view()
        assert refreshed["overdue_review_page"]["total"] == 44 and refreshed["overdue_review_page"]["revision"] != revision
        assert lid not in [row["lead_id"] for row in view(2,refreshed["overdue_review_page"]["revision"])["overdue_lead_review"]]
        f.role(f.business,False)
        assert client.get(url,headers=f.owner).status_code == 403
    print("CRM_OWNER_WORK_VERIFIED:overdue_queue")


def _run(scenario="assignment"):
    from fastapi.testclient import TestClient
    f = build_crm_fixture()
    if scenario == "overdue_queue":
        return verify_overdue_queue(f)
    surface,store,scope,actor,lead,leads,org,business,tenant,owner,foreign,other_actor,other_owner,service,role=(f.surface,f.store,f.scope,f.actor,f.lead,f.leads,f.org,f.business,f.tenant,f.owner,f.foreign,f.other_actor,f.other_owner,f.service,f.role)
    if scenario == "note_history":
        seed_note_history(f)
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        url="/business-workspace/commercial/leads"
        def report(headers=owner):
            r=client.get(url,headers=headers)
            assert r.status_code==200,r.text
            return r.json()
        def lead_row(headers=owner):
            return next(row for row in report(headers)["leads"] if row["lead_id"]==lead.lead_id)
        def post(op,key,values,*,headers=owner,bid=business,revision=None):
            data={"lead_id":lead.lead_id,"expected_updated_at_ms":leads.get(**scope,lead_id=lead.lead_id).updated_at_ms if revision is None else revision,**values}
            body={"action_type":"sales_pipeline@v1","payload":{**scope,"business_id":bid,"user_id":actor,"channel":"web","op":op,"arg":json.dumps(data)}}
            auth={**headers,"x-action-id":key,"x-idempotency-key":key}
            r=client.post("/actions/execute",json=body,headers=auth)
            return r,body,auth
        def verified(op,key,values):
            r,body,auth=post(op,key,values)
            assert r.status_code==200 and r.json()["status"]=="verified",r.text
            assert client.post("/actions/execute",json=body,headers=auth).json()==r.json()
            return r.json()
        if scenario == "note_history":
            revision = lead_row()["updated_at_ms"]
            assert len(lead_row()["notes"]) == 5
            assert all(n["text"] != "Owner observation 00" for n in lead_row()["notes"])

            def query(page, rev=revision, lid=lead.lead_id):
                return {"notes_for": lid, "notes_page": page, "notes_revision": rev}

            def page(n, **params):
                return client.get(url, params=query(n, **params), headers=owner)

            p0 = page(0)
            assert p0.status_code == 200, p0.text
            first = p0.json()
            assert first["lead_id"] == lead.lead_id and first["note_revision"] == revision and first["more"] is True and len(first["notes"]) == 20
            assert first["notes"][0]["text"] == "<redacted>" and "fixture@example.invalid" not in p0.text
            p1 = page(1)
            assert p1.status_code == 200, p1.text
            second = p1.json()
            assert second["more"] is False and len(second["notes"]) == 6 and second["notes"][-1]["text"] == "Owner observation 00"
            assert client.get(url, params=query(1), headers=foreign).status_code == 404
            assert client.get(url, params=query(0), headers=service).status_code == 403
            archived = f.leads.get(**scope, lead_id="lead-unknown")
            ar = page(0, rev=archived.updated_at_ms, lid="lead-unknown")
            assert ar.status_code == 200, ar.text
            assert ar.json()["notes"][0]["text"] == "Archived historical observation"
            f.leads.record_work(**scope, lead_id=f.lead.lead_id, actor_id=f.actor, idempotency_key="concurrent-note", note="New current observation")
            assert page(1).status_code == 409
            fresh = page(0, rev=lead_row()["updated_at_ms"])
            assert fresh.json()["notes"][0]["text"] == "New current observation"
            role(business, False)
            assert page(0).status_code == 403
            print("CRM_OWNER_WORK_VERIFIED:note_history")
            return
        if scenario=="next_action":
            # Current user-local action: canonical business timezone, no external operation, stale and service-key denial.
            from datetime import UTC, datetime

            assert report()["work"]["business_timezone"] == "Europe/Berlin"
            rev = lead_row()["updated_at_ms"]
            local = {"local_start":"2027-01-20T10:00", "timezone":"Europe/Berlin", "next_contact_action":"prepare_offer"}
            for r,_,_ in (post("crm_next","service-next",local,headers=service),
                          post("crm_next","wrong-zone",{**local,"timezone":"Europe/Moscow"}),
                          post("crm_next","dst-gap",{**local,"local_start":"2027-03-28T02:30"}),
                          post("crm_next","dst-fold",{**local,"local_start":"2027-10-31T02:30"}),
                          post("crm_next","invalid-action",{**local,"next_contact_action":"send_message"})):
                assert r.status_code in {403,422} or r.json().get("status") != "verified",r.text
            assert lead_row()["updated_at_ms"] == rev and lead_row()["next_contact_at_ms"] is None
            verified("crm_next","local-next",local)
            assert lead_row()["next_contact_at_ms"] == int(datetime(2027,1,20,9,tzinfo=UTC).timestamp()*1000)
            assert lead_row()["next_contact_action"] == "prepare_offer"
            stale,_,_=post("crm_next","stale-next",{**local,"local_start":"2027-01-21T10:00"},revision=rev)
            assert stale.json().get("status") != "verified" and lead_row()["next_contact_action"] == "prepare_offer"
            verified("crm_stage","terminal-stage",{"stage":"do_not_contact"})
            assert lead_row()["next_contact_at_ms"] is None and lead_row()["next_contact_action"] is None
            forbidden,_,_=post("crm_next","terminal-next",local)
            assert forbidden.json().get("status") != "verified"
            verified("crm_stage","reopen-stage",{"stage":"qualified"})
            assert lead_row()["next_contact_at_ms"] is None
            verified("crm_next","reschedule-next",local)
            org.update(**scope,organization_id=business,idempotency_key="zone-change",timezone_name="Europe/Moscow")
            stale_zone,_,_=post("crm_next","stale-zone",local)
            assert stale_zone.json().get("status") != "verified" and lead_row()["next_contact_action"]=="prepare_offer"
            verified("crm_next","clear-next",{"local_start":None,"timezone":"Europe/Moscow","next_contact_action":None})
            assert lead_row()["next_contact_at_ms"] is None and lead_row()["next_contact_action"] is None
            print("CRM_OWNER_WORK_VERIFIED:next_action")
            return
        if scenario=="assignment":
            take,take_body,take_auth=post("crm_take","take",{})
            assert take.json()["status"]=="verified",take.text
            assert client.post("/actions/execute",json=take_body,headers=take_auth).json()==take.json()
            cross={**take_body,"payload":{**take_body["payload"],"user_id":other_actor}}
            cross_auth={**other_owner,"x-action-id":"take","x-idempotency-key":"take"}
            r=client.post("/actions/execute",json=cross,headers=cross_auth).json()
            assert r["status"]=="blocked" and r["reason"]=="idempotency_authenticated_request_mismatch" and r["details"] in ({},{"details":{}}),r
            changed={**take_body,"payload":{**take_body["payload"],"arg":json.dumps({"lead_id":"lead-unknown","expected_updated_at_ms":leads.get(**scope,lead_id=lead.lead_id).updated_at_ms})}}
            r=client.post("/actions/execute",json=changed,headers=take_auth).json()
            assert r["status"]=="blocked" and r["reason"]=="idempotency_authenticated_request_mismatch" and r["details"] in ({},{"details":{}}),r
            assert lead_row()["assignee"]==actor
            assert set(report()["work"]["assignees"])=={actor,other_actor,"current-staff"}
            assert "foreign-staff" not in json.dumps(report())
            assert "notes" not in lead_row(service)
            first=lead_row()["updated_at_ms"]
            for r,_,_ in (post("crm_assign","foreign-member",{"assignee":"foreign-staff"}),
                          post("crm_assign","revoked-member",{"assignee":"revoked-staff"}),
                          post("crm_assign","service",{"assignee":"current-staff"},headers=service),
                          post("crm_assign","foreign-business",{"assignee":actor},headers=foreign,bid="foreign"),
                          post("crm_assign","extra",{"assignee":"current-staff","text":"not outbound"})):
                assert r.status_code in {403,422} or r.json().get("status") not in {"ok","verified"}, r.text
            assert lead_row()["assignee"]==actor and lead_row()["updated_at_ms"]==first
            verified("crm_assign","assign",{"assignee":"current-staff"})
            stale_take=client.post("/actions/execute",json=take_body,headers=take_auth).json()
            assert stale_take["status"]=="unverified" and not stale_take["details"]
            assert lead_row()["assignee"]=="current-staff"
            stale,_,_=post("crm_assign","stale-clear",{"assignee":""},revision=first)
            assert stale.json().get("status") not in {"ok","verified"},stale.text
            verified("crm_assign","clear",{"assignee":""})
            assert lead_row()["assignee"] is None
            print("CRM_OWNER_WORK_VERIFIED:assignment")
            return
        assert scenario=="owner_note"
        first=lead_row()["updated_at_ms"]
        note="Позвонить  после обеда"
        nr,note_body,note_auth=post("crm_note","safe-note",{"note":note});result=nr.json()
        assert result["status"]=="verified",nr.text
        assert client.post("/actions/execute",json=note_body,headers=note_auth).json()==result
        assert note not in json.dumps(result,ensure_ascii=False) and "Позвонить после обеда" not in json.dumps(result,ensure_ascii=False) and "engine" not in result["details"]["verification"]
        [saved]=lead_row()["notes"]
        assert saved["text"]=="Позвонить после обеда" and saved["by"]==actor
        for key,text in (("private-contact","private@example.org"),("secret-note","token: secret_value"),("private-phone","+7 (999) 123-45-67")):
            r,_,_=post("crm_note",key,{"note":text})
            assert r.status_code==422 and text not in r.text
        assert lead_row()["notes"]==[saved]
        stale_note,_,_=post("crm_note","stale-note",{"note":"Не записывать"},revision=first)
        assert stale_note.json().get("status") not in {"ok","verified"}
        assert lead_row()["notes"]==[saved]

        # Revision-bound absolute time compatibility; changing current revision invalidates old readback.
        next_body={"action_type":"sales_pipeline@v1","payload":{**scope,"user_id":actor,"channel":"web","op":"crm_next","arg":json.dumps({"lead_id":lead.lead_id,"expected_updated_at_ms":lead_row()["updated_at_ms"],"next_contact_at_ms":int(time.time()*1000)+3600000})}}
        next_auth={**owner,"x-action-id":"next-one","x-idempotency-key":"next-one"}
        next_response=client.post("/actions/execute",json=next_body,headers=next_auth).json();assert next_response["status"]=="verified",next_response
        assert client.post("/actions/execute",json=next_body,headers=next_auth).json()==next_response
        stale_note_receipt=client.post("/actions/execute",json=note_body,headers=note_auth).json()
        assert stale_note_receipt["status"]=="unverified" and not stale_note_receipt["details"]
        # Historical unsafe note remains durable but is not returned as plaintext by the new owner read path.
        leads.record_work(**scope,lead_id=lead.lead_id,actor_id=actor,idempotency_key="historical",note="legacy@example.org")
        displaced=client.post("/actions/execute",json=next_body,headers=next_auth).json()
        assert displaced["status"]=="unverified" and not displaced["details"]
        assert "legacy@example.org" not in json.dumps(report()) and "<redacted>" in lead_row()["notes"][0]["text"]
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin","timestamp_ms":int(time.time()*1000),
            "payload":{"business_id":business,"target_user_id":"current-staff","role":"operator","enabled":False}})
        assert "current-staff" not in report()["work"]["assignees"]
        r,_,_=post("crm_assign","staff-revoked-now",{"assignee":"current-staff"})
        assert r.json().get("status") not in {"ok","verified"}
        assert lead_row()["assignee"] is None
        assert all(row["lead_id"]!=lead.lead_id for row in report(foreign)["leads"])
        role(business,False)
        assert client.get(url,headers=owner).status_code==403
        assert post("crm_take","revoked-owner",{})[0].status_code==403
        assert client.post("/actions/execute",json=note_body,headers=note_auth).status_code==403
    print("CRM_OWNER_WORK_VERIFIED:owner_note")


if __name__=="__main__":
    _run(sys.argv[1] if len(sys.argv)>1 else "assignment")


def test_generic_action_audit_does_not_store_owner_note():
    from entrypoints.api.action_models import ExecuteActionRequest
    from entrypoints.api.execute_action_audit_payload import build_execute_action_audit_payload

    secret="Private commercial follow-up plan"
    request=ExecuteActionRequest(action_type="sales_pipeline@v1",payload={"op":"crm_note","arg":json.dumps({"note":secret})})
    payload=build_execute_action_audit_payload(request=request,stage="test",extra_payload={"error_message":secret,"error_type":"ValueError"})
    assert secret not in json.dumps(payload) and payload["request_payload"]["arg"]=="<crm-note-redacted>"
    assert payload["error_type"]=="ValueError"
