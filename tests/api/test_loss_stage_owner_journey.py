"""Actual signed CRM stage changes -> canonical loss evidence readback, no provider effects."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_loss_stage_owner_journey(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment
    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
        "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
        "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_ALLOW_NETWORK":"0",
        "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper",
        "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),"BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),
        "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),"BAI_LEAD_WORK_ENABLED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1",
        "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=140)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CRM_LOSS_EVIDENCE_VERIFIED" in result.stdout


def _run():
    from fastapi.testclient import TestClient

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
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"loss-claims.sqlite")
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
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid)
        role(bid)
    def create(bid,lid,stage):
        sc={"tenant_id":tenant,"business_id":bid}
        customer=customers.ensure_customer_identity(**sc,channel="telegram",external_subject=lid).customer
        conv=conversations.ensure_ingress(**sc,customer_id=customer.customer_id,channel="telegram",route_ref="chat:"+lid,contact_id="msg:"+lid)
        return leads.create(**sc,lead_id=lid,idempotency_key=lid,customer_id=customer.customer_id,conversation_id=conv.conversation_id,
            channel="telegram",status=stage)
    lead=create(business,"lead-primary","qualified")
    unknown=create(business,"lead-unknown","lost")
    create("foreign","lead-other","lost")
    key_store=PersistentApiKeyStore(pepper="isolated-proof-pepper")
    keys=ApiKeyPolicy(store=key_store)
    def session(bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=actor)[1]}
    owner,foreign=session(business),session("foreign")
    service={"x-api-key":key_store.issue(tenant_id=tenant,subject=actor,actor_id=actor,roles=(RoleId.OWNER,),scopes=("provider_control_plane",),metadata={"business_id":business,"principal_kind":"service"})[1]}
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        url="/business-workspace/commercial/funnel-metrics"
        def report(headers=owner):
            response=client.get(url,headers=headers)
            assert response.status_code==200,response.text
            return response.json()["loss_stage_review"]
        def post_stage(stage,key,*,revision=None,headers=owner,bid=business,extra=None):
            data={"lead_id":lead.lead_id,"stage":stage,"expected_updated_at_ms":leads.get(**scope,lead_id=lead.lead_id).updated_at_ms if revision is None else revision,**(extra or {})}
            body={"action_type":"sales_pipeline@v1","payload":{**scope,"business_id":bid,"user_id":actor,"channel":"web","op":"crm_stage","arg":json.dumps(data)}}
            auth={**headers,"x-action-id":key,"x-idempotency-key":key}
            r=client.post("/actions/execute",json=body,headers=auth)
            return r,body,auth
        def stage(stage,key):
            r,body,auth=post_stage(stage,key)
            assert r.status_code==200 and r.json()["status"]=="verified", r.text
            assert client.post("/actions/execute",json=body,headers=auth).json()==r.json()
            return r.json()
        [unbound]=report()["unknown"]
        assert unbound["lead_id"]==unknown.lead_id and unbound["prior_stage_fact_id"] is None
        assert report(foreign)["unknown"][0]["lead_id"]=="lead-other"
        for response,_,_ in (post_stage("lost","service",headers=service),post_stage("lost","foreign",headers=foreign,bid="foreign"),
                post_stage("not_a_stage","invalid-stage"),post_stage("lost","extra-field",extra={"text":"must not send"})):
            assert response.status_code==403 or response.json().get("status") not in {"ok","verified"}, response.text
        assert leads.get(**scope,lead_id=lead.lead_id).status=="qualified"
        original_revision=lead.updated_at_ms
        stage("lost","owner-loss-1")
        [loss]=report()["qualified"]
        assert loss["lead_id"]==lead.lead_id and loss["prior_stage_fact_id"] and loss["fact_id"]!=loss["prior_stage_fact_id"]
        stale,_,_=post_stage("won","stale-stage",revision=original_revision)
        assert stale.json().get("status") not in {"ok","verified"},stale.text
        assert report()["qualified"]==[loss]

        # A note or repetition cannot silently rewrite the actual first loss transition.
        leads.record_work(**scope,lead_id=lead.lead_id,actor_id=actor,idempotency_key="late-note",note="sensitive reason not exposed",status="lost")
        assert report()["qualified"]==[loss]
        stage("contacted","owner-reopens")
        assert "qualified" not in report()
        stage("lost","owner-loss-2")
        [second]=report()["contacted"]
        assert second["fact_id"]!=loss["fact_id"] and second["prior_stage_fact_id"]!=loss["prior_stage_fact_id"]
        leads.archive(**scope,lead_id=lead.lead_id,idempotency_key="archive")
        assert report()["contacted"]==[{**second,"archived":True}]
        assert "sensitive reason" not in json.dumps(report())
        assert "contacted" not in report(foreign)
        role(business,False)
        assert client.get(url,headers=owner).status_code==403
    print("CRM_LOSS_EVIDENCE_VERIFIED")


if __name__=="__main__":
    _run()
