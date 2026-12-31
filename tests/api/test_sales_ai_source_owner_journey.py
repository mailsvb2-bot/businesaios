"""Authenticated source-bound owner draft through isolated RuntimeExecutor, synthetic inference only."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_sales_ai_source_owner_journey(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "sitecustomize.py").write_text("""
import json, os
from pathlib import Path
import runtime._internal.effect_router as router

def synthetic(**kwargs):
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    assert kwargs["provider"] == "gigachat"
    from application.business_flows.sales_ai import provider_target
    assert kwargs["expected_target"] == provider_target("gigachat")
    assert "private@example.org" not in kwargs["user"]
    path = Path(os.environ["BAI_TEST_AI_CALL_LOG"])
    with path.open("a") as out:
        out.write("synthetic"+chr(10))
    if "неопределенный" in kwargs["user"]:
        return {"ok":False,"error":"synthetic_unknown"}
    return {"ok": True, "provider": "gigachat", "model": "synthetic", "text": json.dumps({"intent":"booking","reply":"Согласуем дату","need_is_specific":True,"purchase_intent_explicit":True,"explicit_human_request":False,"sensitive_context":False,"negative_sentiment":False,"purchase_readiness":0.9,"confidence":0.95})}
router.call_marketing_llm = synthetic
""", encoding="utf-8")
    env={**_clean_test_environment(tmp_path),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
         "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
         "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant",
         "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"BUSINESAIOS_ALLOW_NETWORK":"0",
         "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper","BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
         "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
         "BAI_CUSTOMER_CARD_SALES_ENABLED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_SALES_BUSINESS_SCOPE_REQUIRED":"1",
         "LLM_PROVIDER":"gigachat","MARKETING_LLM_PROVIDER":"gigachat","BAI_TEST_AI_CALL_LOG":str(tmp_path/"provider.log"),
         "PYTHONPATH":os.pathsep.join((str(fixture),str(Path(__file__).resolve().parents[2])))}
    result=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=100)
    assert result.returncode==0,result.stdout+result.stderr
    assert "SALES_AI_SOURCE_OWNER_VERIFIED" in result.stdout


def _run():
    from fastapi.testclient import TestClient

    from application.business_flows import sales_ai as sa
    from application.business_flows.sales_inbound import record_message
    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from crm.customer_registry import CustomerRegistry
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from governance.rbac_contract import RoleId
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from security.secret_vault import build_default_secret_vault

    surface=build_platform_boot_surface()
    store=surface.dependency_container.canonical_business_event_store()
    claims=SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"source-claims.sqlite")
    org=OrganizationRegistry(event_store=store,idempotency_store=claims)
    customers=CustomerRegistry(event_store=store,idempotency_store=claims,pii_vault=build_default_secret_vault())
    tenant,business,actor="tenant-a","business-a","owner"
    def event(kind,payload,who=actor,bid=business):
        store.append_event({"tenant_id":tenant,"event_type":kind,"user_id":who,"timestamp_ms":int(time.time()*1000),
            "payload":{**payload,"business_id":bid,"tenant_id":tenant}})
    for bid in (business,"foreign"):
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid)
        event("admin_role_set",{"target_user_id":actor,"role":"owner","enabled":True},bid=bid)
    def setting(key,value):
        event("business_admin@v1",{"step":"setting_set","key":key,"value":value,
              **({"ai_consent_target": sa.provider_target(sa.provider_key()), "ai_consent_epoch": str(time.time_ns())} if key=="sales_ai" and value=="on" else {})})
    setting("sales_ai","on")
    customer=customers.ensure_customer_identity(tenant_id=tenant,business_id=business,channel="telegram",external_subject="300").customer
    other=customers.ensure_customer_identity(tenant_id=tenant,business_id=business,channel="telegram",external_subject="301").customer
    def inbound(eid,text):
        sales,consent=sa.read_snapshot(store,tenant,business)
        capture=sa.capture_context(consent,business,sa.provider_key())
        fact=record_message(sales,channel="telegram",subject="300",name="Fixture",source_ref="managed_bot",
            event_id=eid,text=text,ai_allowed=bool(capture))
        if capture:
            fact["ai_capture_context"]=capture
        event("sales_pipeline@v1",fact,who="300")
    inbound("one","Запись: private@example.org")
    key_store=PersistentApiKeyStore(pepper="isolated-proof-pepper")
    keys=ApiKeyPolicy(store=key_store)
    def session(who,bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=who)[1]}
    owner,foreign,claimant=session(actor,business),session(actor,"foreign"),session("claimant",business)
    service={"x-api-key":key_store.issue(tenant_id=tenant,subject=actor,actor_id=actor,roles=(RoleId.OWNER,),scopes=("provider_control_plane",),metadata={"business_id":business,"principal_kind":"service"})[1]}
    log=Path(os.environ["BAI_TEST_AI_CALL_LOG"])
    def count():
        return len(log.read_text().splitlines()) if log.exists() else 0
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        url="/business-workspace/customers?customer_id="+customer.customer_id
        def row(headers=owner):
            response=client.get(url,headers=headers)
            assert response.status_code==200,response.text
            return response.json()["sales"]["leads"][0]
        def submit(key,coordinates,headers=owner,bid=business,who=actor):
            return client.post("/actions/execute",json={"action_type":"sales_pipeline@v1","payload":{"tenant_id":tenant,
                "business_id":bid,"user_id":who,"channel":"web","op":"crm_ai_draft","arg":json.dumps(coordinates)}},
                headers={**headers,"x-action-id":key,"x-idempotency-key":key})
        first=row()
        assert first["ai_triage"]=="новое сообщение — ждёт Вашего решения" and first["ai_draft"] is None
        assert row(claimant)["ai_source_action"] is None
        coordinates=first["ai_source_action"]["arg"]
        assert submit("foreign-source",coordinates,headers=foreign,bid="foreign").json()["status"]!="verified"
        assert submit("claim-source",coordinates,headers=claimant,who="claimant").json()["status"]!="verified"
        assert submit("service-source",coordinates,headers=service).json()["status"]!="verified"
        assert submit("foreign-customer",{**coordinates,"customer_id":other.customer_id}).json()["status"]!="verified"
        assert submit("raw-text",{**coordinates,"text":"not allowed"}).json()["status"]!="verified"
        assert count()==0
        inbound("two","Новое сообщение: private@example.org")
        assert submit("stale-source",coordinates).json()["status"]!="verified" and count()==0
        current=row()["ai_source_action"]["arg"]
        previous_endpoint=os.environ.get("GIGACHAT_BASE_URL")
        os.environ["GIGACHAT_BASE_URL"]="https://alternate.sberbank.ru/api/v1"
        assert row()["ai_source_action"] is None
        assert submit("changed-endpoint",current).json()["status"]!="verified" and count()==0
        if previous_endpoint is None: os.environ.pop("GIGACHAT_BASE_URL")
        else: os.environ["GIGACHAT_BASE_URL"]=previous_endpoint
        result=submit("source-now",current).json()
        assert result["status"]=="verified",result
        assert result["details"]["customer_message_sent"] is False
        assert "Согласуем дату" not in json.dumps(result,ensure_ascii=False)
        assert count()==1 and row()["ai_draft"]=="🤖 Черновик: Согласуем дату" and row()["ai_source_action"] is None
        assert submit("repeat-source",current).json()["status"]=="verified" and count()==1
        mismatch=submit("source-now",{**current,"source_digest":"f"*64}).json()
        assert mismatch["status"]=="blocked" and mismatch["reason"]=="idempotency_authenticated_request_mismatch" and mismatch["details"] in ({},{"details":{}}) and count()==1
        setting("sales_ai","off")
        stale=submit("source-now",current).json()
        assert stale["status"]=="unverified" and not stale["details"] and count()==1
        assert row()["ai_draft"] is None and row()["ai_source_action"] is None
        assert submit("revoked-source",current).json()["status"]!="verified" and count()==1
        setting("sales_ai","on")
        assert row()["ai_draft"] is None and row()["ai_source_action"] is None
        inbound("three","неопределенный результат")
        uncertain=row()["ai_source_action"]["arg"]
        assert submit("unknown-source",uncertain).json()["status"]!="verified" and count()==2
        assert row()["ai_source_action"] is None and row()["ai_triage"]=="требуется сверка — повтора нет"
        assert submit("unknown-repeat",uncertain).json()["status"]!="verified" and count()==2
        inbound("four","Следующее обращение")
        new=row()["ai_source_action"]["arg"]
        event("admin_role_set",{"target_user_id":actor,"role":"owner","enabled":False})
        assert row()["ai_source_action"] is None
        assert submit("revoked-owner",new).json()["status"]!="verified" and count()==2
    print("SALES_AI_SOURCE_OWNER_VERIFIED")


def test_source_command_category_is_advisory_execution_not_free_or_outbound():
    from contracts.action_impact_contract import ActionCategory, ActionExecutionContext
    from core.safety.controls.action_budget.models import is_budget_free_local_management
    from core.safety.operational.action_classifier import ActionClassifier
    from core.safety.operational.action_registry import build_default_operational_action_registry

    action="sales_pipeline@v1"
    body={"tenant_id":"t","business_id":"b","actor_id":"u","user_id":"u","channel":"web","op":"crm_ai_draft",
          "arg":json.dumps({"lead_id":"lead_a","customer_id":"cust","source_digest":"a"*64,"review_context":"b"*64}),
          "meta":{"actor_id":"u","role_ids":["owner"],"authenticated_command":{"source":"authenticated_api","subject":"u","business_id":"b","principal_kind":"user"}}}
    classifier=ActionClassifier(build_default_operational_action_registry())
    def category(payload):
        return classifier.classify(ActionExecutionContext(tenant_id="t",user_id="u",action_name=action,payload=payload)).category
    assert category(body) is ActionCategory.EXECUTION and not is_budget_free_local_management(action,body)
    assert category({**body,"arg":json.dumps({"lead_id":"lead_a","message":"text"})}) is ActionCategory.OUTBOUND
    body["meta"]["authenticated_command"]["principal_kind"]="service"
    assert category(body) is ActionCategory.OUTBOUND


if __name__=="__main__":
    _run()
