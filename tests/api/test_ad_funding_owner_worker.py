"""Actual signed API -> process-isolated RuntimeExecutor -> SQLite budget owner."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def test_ad_funding_owner_worker(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev", "BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1",
           "STORAGE_BACKEND":"sqlite", "DATA_DIR":str(tmp_path), "BUSINESAIOS_DATA_DIR":str(tmp_path),
           "BUSINESAIOS_HOME":str(tmp_path/"home"), "RUNTIME_DIR":str(tmp_path/"runtime"),
           "TENANT_ID":"parent-tenant", "ENV":"dev", "RUN_MODE":"demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper", "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"), "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "BAI_AD_SPEND_MUTATIONS_ENABLED":"0", "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AD_FUNDING_OWNER_WORKER_VERIFIED" in result.stdout


def _run():
    from fastapi.testclient import TestClient

    from application.business_flows.automation_policy import budget_state
    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore

    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"funding-claims.sqlite")
    org = OrganizationRegistry(event_store=store,idempotency_store=claims)
    tenant, business, actor = "tenant-a","business-a","owner"
    for bid in (business,"foreign"):
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid)
    def grant(who, bid, enabled):
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"admin",
            "timestamp_ms":int(time.time()*1000),"payload":{"target_user_id":who,"role":"owner","business_id":bid,"enabled":enabled}})
    grant(actor,business,True)
    grant("other-owner",business,True)
    grant(actor,"foreign",True)
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    def session(who,bid):
        return {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=bid,subject=who)[1]}
    owner, other, foreign = session(actor,business),session("other-owner",business),session(actor,"foreign")
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        def submit(key,op,params,headers=owner,who=actor,bid=business):
            return client.post("/actions/execute",json={"action_type":"business_admin@v1","payload":{"tenant_id":tenant,
                "business_id":bid,"user_id":who,"channel":"web","op":op,"arg":json.dumps(params)}},
                headers={**headers,"x-action-id":key,"x-idempotency-key":key})
        limits={"daily":100,"weekly":200,"monthly":300,"total":400}
        initial={"scope":"BUSINESS:","revision":0,"currency":"RUB","timezone":"Europe/Moscow","limits":limits,"emergency_stop":False}
        set_result=submit("fund-set","ad_budget_set",initial)
        print("SET_RESULT", set_result.status_code, set_result.text)
        assert set_result.status_code==200 and set_result.json()["status"]=="verified",set_result.text
        assert set_result.json()["details"]["budget_result"]["revision"]==1
        assert set_result.json()["details"]["financial_write_authorized"] is False
        assert submit("fund-set","ad_budget_set",initial).json()==set_result.json()
        stale=submit("fund-stale-distinct","ad_budget_set",initial).json()
        assert stale["status"]=="blocked" and stale["reason"]=="advertising_budget_revision_changed"
        stale_sync=submit("fund-stale-sync","ad_budget_sync",{"scope":"BUSINESS:","revision":0,"account_id":"fixture","campaign_id":7,"report_date":"2026-01-01"}).json()
        assert stale_sync["status"]=="blocked" and stale_sync["reason"]=="advertising_budget_revision_changed"
        assert submit("fund-set","ad_budget_set",{**initial,"emergency_stop":True}).json()["status"]=="blocked"
        assert submit("fund-set","ad_budget_set",initial,headers=other,who="other-owner").json()["status"]=="blocked"
        assert submit("fund-set","ad_budget_set",initial,headers=foreign,bid="foreign").json()["status"]=="blocked"
        # An unbound operation cannot replay the prior actor-bound result.
        reverse=submit("fund-set","ad_budget_status",initial)
        assert reverse.json()["status"]=="blocked" and "budget_result" not in reverse.json()["details"]
        hold={"scope":"BUSINESS:","revision":1,"reservation_id":"local-one","currency":"RUB","amount_minor":23}
        held=submit("fund-hold","ad_budget_hold",hold)
        assert held.json()["status"]=="verified",held.text
        assert held.json()["details"]["budget_result"]["reservation"]["status"]=="held"
        assert submit("fund-set","ad_budget_set",initial).json()["status"]=="unverified"
        release={"scope":"BUSINESS:","revision":2,"reservation_id":"local-one"}
        released=submit("fund-release","ad_budget_release",release)
        assert released.json()["status"]=="verified",released.text
        view=client.get("/business-workspace/ads/budget",headers=owner).json()
        assert view["revision"]==3 and view["policies"]["BUSINESS:"]["limits"]==limits
        assert view["reservations"]["local-one"]["status"]=="released"
        assert view["provider_spending_enabled"] is False and view["confirmed_expenses_minor"] is None
        assert budget_state(store,tenant,business)[2]["revision"]==3
        assert budget_state(store,tenant,"foreign")[2]["revision"]==0
        grant(actor,business,False)
        assert submit("fund-release","ad_budget_release",release).status_code==403
        assert submit("fund-new","ad_budget_set",{**initial,"revision":3}).status_code==403
    print("AD_FUNDING_OWNER_WORKER_VERIFIED")


if __name__=="__main__":
    _run()
