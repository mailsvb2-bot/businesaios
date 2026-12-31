"""Existing sealed growth plans and canonical lead facts, signed read-only history."""
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.api.test_crm_owner_work_journey import build_crm_fixture


def seed_growth_history(f):
    from application.decisioning.authenticated_command import mature_work_binding
    from core.growth.strategy.contracts import GrowthGoalV1, GrowthHypothesisV1, GrowthSignalV1, StrategyPlanV1
    from core.growth.strategy.plan_manifest import persist_plan_manifest
    from core.growth.strategy.service import GrowthStrategyService

    def batch(business, ids, n, actor=f.actor):
        scope = {"tenant_id":f.tenant,"business_id":business}
        fp = format(n,"064x")
        goal = GrowthGoalV1(primary_stage="activation",horizon_days=30,kpi="canonical_mature_lead_qualification_30d",
                            target_delta_pct=0.0,constraints=("mature-qualification:"+fp,))
        now = int(time.time()*1000)-10000
        h = GrowthHypothesisV1(hypothesis_id="history-hyp-"+str(n),tenant_id=f.tenant,business_id=business,created_ms=now,
                              stage="activation",metric=goal.kpi,horizon_days=30,
                              action_hints={"mature_qualification_fingerprint":fp,"review_lead_ids":ids,"external_writes":False,"budget_minor":0})
        plan=StrategyPlanV1(tenant_id=f.tenant,created_ms=now,goal=goal,signals=GrowthSignalV1(tenant_id=f.tenant),top_hypotheses=(h,),
                            notes=("mature_qualification_evidence_only","no_llm","advisory_ranking_only","decision_idempotent","manifest_sealed"))
        coords={**scope,"user_id":actor,"decision_id":"api-command:"+f.tenant+":mature-qualification-"+fp,"correlation_id":"fixture-"+str(n)}
        persist_plan_manifest(f.store,**coords,plan=plan)
        GrowthStrategyService(event_store=f.store).generate_backlog_with_proof(**coords,goal=goal)
        assert mature_work_binding(f.store,f.tenant,business,actor,fp,ids[0])
        for lid in ids:
            f.create(business,lid,"new")
            f.leads.record_work(**scope,lead_id=lid,actor_id=actor,idempotency_key="review-"+lid,
                next_contact_at_ms=int(time.time()*1000)+86400000,next_contact_action="clarify_need",growth_review=fp,
                event_metadata={"decision_id":"api-command:"+f.tenant+":review-"+lid})
        return fp
    for i in range(3):
        batch(f.business,[f"history-{j:03d}" for j in range(i*20,min((i+1)*20,53))],i+1)
    batch("foreign",["foreign-history"],4)
    batch(f.business,["other-owner-history"],5,f.other_actor)


def verify():
    from fastapi.testclient import TestClient
    f=build_crm_fixture()
    seed_growth_history(f)
    with TestClient(f.surface.http_app,base_url="https://testserver") as client:
        url="/business-workspace/commercial/funnel-metrics"
        first=client.get(url,headers=f.owner)
        assert first.status_code==200, first.text
        a=first.json()["mature_growth_work"]
        assert len(a["rows"])==50 and a["limited"]
        revision=a.get("history_page",{}).get("revision","0"*64)
        second=client.get(url,headers=f.owner,params={"growth_history_page":1,"growth_history_revision":revision})
        assert second.status_code==200, "older canonical owner evidence cannot be read: "+second.text
        b=second.json()["mature_growth_work"]
        assert len(b["rows"])==3
        assert {r["lead_id"] for r in a["rows"]+b["rows"]}=={f"history-{i:03d}" for i in range(53)}
        assert b["history_page"]=={"page":1,"total":53,"revision":revision}
        assert client.get(url,headers=f.foreign,params={"growth_history_page":1,"growth_history_revision":revision}).status_code==409
        assert client.get(url,headers=f.other_owner,params={"growth_history_page":1,"growth_history_revision":revision}).status_code==409
        assert client.get(url,headers=f.owner,params={"growth_history_page":1}).status_code==422
        assert client.get(url,headers=f.owner,params={"growth_history_page":9,"growth_history_revision":revision}).status_code==409
        assert not a["causality_proven"] and not a["outreach_sent"] and not b["causality_proven"] and not b["outreach_sent"]
        lead_id=b["rows"][-1]["lead_id"]
        assert client.get("/business-workspace/commercial/leads/"+lead_id+"/context",headers=f.owner).status_code==200
        assert client.get("/business-workspace/commercial/leads/"+lead_id+"/context",headers=f.foreign).status_code==404
        f.leads.record_work(**f.scope,lead_id=lead_id,actor_id=f.actor,idempotency_key="qualified-"+lead_id,status="qualified")
        assert client.get(url,headers=f.owner,params={"growth_history_page":1,"growth_history_revision":revision}).status_code==409
        f.role(f.business,False)
        assert client.get(url,headers=f.owner).status_code==403
    print("GROWTH_HISTORY_OWNER_VERIFIED")


@pytest.mark.parametrize("backend",["sqlite","postgres"])
def test_growth_history_owner_journey(tmp_path,backend):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment
    env={**_clean_test_environment(),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
        "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
        "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_ALLOW_NETWORK":"0",
        "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper",
        "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),"BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),
        "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),"BAI_LEAD_WORK_ENABLED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1",
        "BAI_BUSINESS_TIMEZONE_CANONICAL_ENABLED":"1","PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if backend=="postgres":
        dsn=os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated PostgreSQL fixture not supplied")
        u=urlparse(dsn)
        assert (u.hostname,u.username,u.path)==("127.0.0.1","bai_stage37","/bai_stage37_proof")
        env.update(STORAGE_BACKEND="postgres",POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=240)
    assert result.returncode==0,result.stdout+result.stderr
    assert "GROWTH_HISTORY_OWNER_VERIFIED" in result.stdout


if __name__=="__main__":
    verify()
