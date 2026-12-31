"""Actual standalone boot and signed worker, local encrypted index, synthetic sealed provider."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_direct_control_plane_worker(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    # Python invokes this fixture in BOTH the API and real worker subprocesses.
    # No production import hook or provider configuration is changed.
    (tmp_path / "sitecustomize.py").write_text("""
import json, os
from types import SimpleNamespace
import interfaces.ads.effects_http_client as http

def post(**kw):
    assert os.environ["BUSINESAIOS_ALLOW_NETWORK"] == "0"
    url, data = kw["url"], kw["data"]
    if url.endswith("/clients"):
        assert data["method"] == "get"
        if "Client-Login" not in kw["headers"]:
            assert kw["headers"]["Authorization"] == "Bearer synthetic-access"
        payload = {"result":{"Clients":[{"Login":"cabinet","ClientId":42,"Currency":"RUB"}]}}
    elif url.endswith("/campaigns"):
        assert data["method"] == "get" and kw["headers"]["Client-Login"]=="cabinet"
        payload={"result":{"Campaigns":[{"Id":7,"Name":"Synthetic campaign","State":"ON","Status":"ACCEPTED"}]}}
    elif url.endswith("/adgroups"):
        assert data["method"] == "get" and data["params"]["SelectionCriteria"]["CampaignIds"]==[7]
        payload={"result":{"AdGroups":[{"Id":11,"Name":"Synthetic group","CampaignId":7,"Status":"ACCEPTED"}]}}
    elif url.endswith("/live/v4/json/"):
        assert data["param"]["Action"] == "Get" and data["token"] == "synthetic-access"
        payload = {"data":{"Accounts":[{"AccountID":42,"Login":"cabinet","Amount":12.5,"Currency":"RUB"}]}}
    else:
        raise AssertionError("unexpected provider request")
    with open(os.environ["DATA_DIR"]+"/calls.jsonl","a") as f: f.write(json.dumps([os.environ["TENANT_ID"],url])+"\\n")
    return SimpleNamespace(status=200,json=payload,text=json.dumps(payload))

def form(**kw):
    assert kw["url"] == "https://oauth.yandex.ru/token"
    assert kw["data"]["code"] == "synthetic-code"
    response = {"access_token":"synthetic-access","refresh_token":"synthetic-refresh","expires_in":600}
    with open(os.environ["DATA_DIR"]+"/calls.jsonl","a") as f: f.write(json.dumps([os.environ["TENANT_ID"],kw["url"]])+"\\n")
    return SimpleNamespace(status=200,json=response,text=json.dumps(response))

http.http_post = post
http.http_post_form = form
""")
    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
           "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
           "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper","BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_ADS_PER_CONNECTION_READINESS_ENABLED":"1","BUSINESAIOS_AD_CONNECTIONS":"1",
           "BAI_AD_SPEND_PROVIDER_ENABLED":"1","BAI_AD_SPEND_MUTATIONS_ENABLED":"0","BUSINESAIOS_ALLOW_NETWORK":"0",
           "YANDEX_DIRECT_CLIENT_ID":"test-app","YANDEX_DIRECT_CLIENT_SECRET_REF":"fixture-ref","fixture-ref":"synthetic-app-secret",
           "BAI_AD_OAUTH_REDIRECT_URI":"https://owner.example/oauth/yandex-direct/callback",
           "PYTHONPATH":os.pathsep.join([str(tmp_path),str(Path(__file__).resolve().parents[2])])}
    run = subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=140)
    assert run.returncode == 0,run.stdout+run.stderr
    assert "DIRECT_CONTROL_PLANE_WORKER_VERIFIED" in run.stdout


def _run():
    import asyncio
    from urllib.parse import parse_qs, urlparse

    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.ads.connector_wiring import registered_ad_provider_transport

    original_run=subprocess.run
    def diagnose(*args,**kwargs):
        try:
            return original_run(*args,**kwargs)
        except subprocess.CalledProcessError as exc:
            print("worker failure",exc.stderr,exc.stdout,flush=True)
            raise
    subprocess.run=diagnose
    surface=build_platform_boot_surface()
    store=surface.dependency_container.canonical_business_event_store()
    org=OrganizationRegistry(event_store=store,idempotency_store=SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"claims.sqlite"))
    tenant,business,actor="tenant-a","business-a","owner"
    base="/business-workspace/ads/yandex-direct"
    for tid,bid in [(tenant,business),(tenant,"foreign"),("tenant-b","business-a")]:
        org.create(tenant_id=tid,business_id=bid,organization_id=bid,idempotency_key=bid)
    def grant(tid,bid,who,enabled):
        store.append_event({"tenant_id":tid,"event_type":"admin_role_set","user_id":"admin",
            "timestamp_ms":int(time.time()*1000),"payload":{"target_user_id":who,"role":"owner","business_id":bid,"enabled":enabled}})
    grant(tenant,business,actor,True)
    grant("tenant-b",business,actor,True)
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    def session(tid,bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tid,business_id=bid,subject=actor)[1]}
    owner,foreign,other=session(tenant,business),session(tenant,"foreign"),session("tenant-b",business)
    calls=Path(os.environ["DATA_DIR"])/"calls.jsonl"
    def count():
        return len(calls.read_text().splitlines()) if calls.exists() else 0
    with TestClient(surface.http_app,base_url="https://owner.example") as api:
        assert api.get(base,headers=foreign).status_code==403
        assert api.post(base+"/connect",headers=foreign).status_code==403
        assert not calls.exists() and registered_ad_provider_transport(tenant) is None
        assert api.post(base+"/connect/complete",json={"state":[]},headers=other).status_code==422
        assert not (Path(os.environ["DATA_DIR"])/"tenant-b"/"ads_creative_staging.oauth.sqlite3").exists()
        assert api.get(base,headers=owner).json()["connections"]==[]
        assert api.get(base,headers=other).json()["connections"]==[]
        start=api.post(base+"/connect",headers=owner)
        assert start.status_code==200,start.text
        state=parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
        body={"state":state,"code":"synthetic-code","account_id":"cabinet"}
        assert api.post(base+"/connect/complete",json=body,headers=other).status_code==403
        complete=api.post(base+"/connect/complete",json=body,headers=owner)
        assert complete.status_code==200,complete.text
        assert count()==2 and "synthetic-access" not in complete.text
        assert api.post(base+"/connect/complete",json=body,headers=owner).status_code==403 and count()==2
        assert api.get(base,headers=owner).json()["connections"][0]["connected"] is True
        assert api.get(base,headers=other).json()["connections"]==[]
        def submit(key,op,arg,h=owner,tid=tenant,bid=business):
            return api.post("/actions/execute",json={"action_type":"business_admin@v1","payload":{"tenant_id":tid,
                "business_id":bid,"user_id":actor,"channel":"web","op":op,"arg":arg}},
                headers={**h,"x-action-id":key,"x-idempotency-key":key})
        assert submit("foreign","ad_funding_check","cabinet",foreign,bid="foreign").status_code==403
        absent=submit("absent","ad_funding_check","cabinet",other,tid="tenant-b")
        assert absent.json()["status"] in {"blocked","unverified"},absent.text
        assert count()==2
        check=submit("currency","ad_funding_check","cabinet")
        assert check.json()["status"]=="verified",check.text
        balance=submit("balance","ad_balance","cabinet")
        assert balance.json()["status"]=="verified",balance.text
        assert balance.json()["details"]["balance"]["balance_minor"]==1250
        assert count()==4
        arg=json.dumps({"scope":"BUSINESS:","account_id":"cabinet","amount_minor":1000,"currency":"RUB","request_key":"handoff"})
        handoff=submit("handoff","ad_funding_handoff",arg)
        assert handoff.json()["status"]=="verified",handoff.text
        assert handoff.json()["details"]["credited"] is False
        view=api.get(base,headers=owner).json()
        assert view["funding_history"][0]["manual_cabinet_url"]=="https://direct.yandex.ru/"
        assert "credential_version" not in repr(view) and "synthetic-access" not in repr(view)
        assert count()==4 and registered_ad_provider_transport(tenant) is None and os.environ["TENANT_ID"]=="parent-tenant"
        assert all(json.loads(row)[0]==tenant for row in calls.read_text().splitlines()[2:])
        invalid=submit("foreign-target","ad_targets","foreign | 7")
        assert invalid.json()["status"]!="verified" and count()==4
        selected=submit("campaigns","ad_targets","")
        assert selected.json()["status"]=="verified",selected.text
        assert selected.json()["details"]["financial_write_authorized"] is False
        view=api.get(base,headers=owner).json()
        assert view["campaigns"]==[{"campaign_id":"7","name":"Synthetic campaign","state":"ON","status":"ACCEPTED","account_id":"cabinet"}]
        assert view["account_currencies"]=={"cabinet":"RUB"}
        assert not api.get(base,headers=other).json()["campaigns"]
        assert submit("bad-campaign","ad_targets","cabinet | 9").json()["status"]!="verified" and count()==6
        groups=submit("groups","ad_targets","cabinet | 7")
        assert groups.json()["status"]=="verified",groups.text
        view=api.get(base,headers=owner).json()
        assert view["ad_groups"]["cabinet|7"]==[{"ad_group_id":"11","name":"Synthetic group","campaign_id":"7","status":"ACCEPTED"}]
        assert "credential_versions" not in repr(view)
        assert count()==7 and submit("groups","ad_targets","cabinet | 7").json()==groups.json() and count()==7
        local=surface.dependency_container.authenticated_decision_command_binding.direct_transport(tenant)
        assert local.gateway is None and local.idempotency_store is None
        asyncio.run(local.tokens.put(tenant_id=tenant,platform="yandex_direct",account_id=business+"::cabinet",token={"access_token":"rotated-test","expires_in":600}))
        assert submit("campaigns","ad_targets","").json()["status"]=="unverified"
        assert submit("groups","ad_targets","cabinet | 7").json()["status"]=="unverified"
        assert not api.get(base,headers=owner).json()["campaigns"]
        assert not api.get(base,headers=owner).json()["ad_groups"]
        assert submit("currency","ad_funding_check","cabinet").json()["status"]=="unverified"
        assert submit("balance","ad_balance","cabinet").json()["status"]=="unverified"
        assert submit("handoff","ad_funding_handoff",arg).json()["status"]=="unverified"
        asyncio.run(local.tokens.delete(tenant_id=tenant,platform="yandex_direct",account_id=business+"::cabinet"))
        assert api.get(base,headers=owner).json()["connections"]==[]
        # Race: the role disappears after real synthetic OAuth exchange, before
        # committing the credential to the shared encrypted index.
        start=api.post(base+"/connect",headers=owner)
        new_state=parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
        from runtime.ads.connector_wiring import YandexOAuthExchanger
        original_exchange=YandexOAuthExchanger.exchange
        async def revoke_during_exchange(self, **kwargs):
            result=await original_exchange(self, **kwargs)
            grant(tenant,business,actor,False)
            return result
        YandexOAuthExchanger.exchange=revoke_during_exchange
        try:
            denied=api.post(base+"/connect/complete",json={**body,"state":new_state},headers=owner)
            assert denied.status_code==403,denied.text
        finally:
            YandexOAuthExchanger.exchange=original_exchange
        assert asyncio.run(local.tokens.get(tenant_id=tenant, platform="yandex_direct", account_id=business+"::cabinet")) is None
        assert api.get(base,headers=owner).status_code==403
        assert api.post(base+"/connect",headers=owner).status_code==403
        assert submit("handoff","ad_funding_handoff",arg).status_code==403
        assert count()==9
    print("DIRECT_CONTROL_PLANE_WORKER_VERIFIED")


if __name__=="__main__":
    _run()
