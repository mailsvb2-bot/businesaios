"""Authenticated actual owner readback of synthetic purged group cohorts."""
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest


def _isolated(tmp_path, dsn=None):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment
    env={**_clean_test_environment(tmp_path),"APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
         "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
         "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
         "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper","BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),
         "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),"BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
         "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if dsn:
        p=urlparse(dsn)
        assert p.hostname=="127.0.0.1" and p.path=="/bai_acg4_proof"
        env.update(STORAGE_BACKEND="postgres",POSTGRES_DSN=dsn,DATABASE_URL=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=100)
    assert result.returncode==0,result.stdout+result.stderr
    assert "GROUP_CALIBRATION_OWNER_OK" in result.stdout


def test_group_calibration_owner_sqlite(tmp_path):
    _isolated(tmp_path)


def test_group_calibration_owner_postgres(tmp_path):
    dsn=os.getenv("BAI_TEST_ACG4_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated calibration PostgreSQL DSN not supplied")
    _isolated(tmp_path,dsn)


def _run():
    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from tests.browser.group_calibration_fixture import boot_with_synthetic_provider, seed_calibration
    from tests.support.owner_access import owner_access

    surface,calls=boot_with_synthetic_provider(build_platform_boot_surface)
    store=surface.dependency_container.canonical_business_event_store()
    scope={"tenant_id":"tenant-a","business_id":"business-a"}
    actor="owner"
    add_unknown=seed_calibration(store,scope,actor)
    foreign={"tenant_id":"tenant-a","business_id":"foreign"}
    OrganizationRegistry(event_store=store,idempotency_store=InMemoryIdempotencyStore()).create(**foreign,organization_id="foreign",idempotency_key="foreign")
    owner_access(store,foreign["tenant_id"],foreign["business_id"],True,actor=actor)
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    def session(s):
        return {"x-api-key":keys.issue_owner_session(**s,subject=actor)[1]}
    headers=session(scope)
    route="/business-workspace/commercial/funnel-metrics"
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        assert client.get(route).status_code in (401,403)
        def read(auth):
            resp=client.get(route,headers=auth)
            assert resp.status_code==200,resp.text
            return resp.json()["buyer_qualification"]["calibration_readiness"]
        result=read(headers)
        [row]=result["channels"]
        assert row["status"]=="ready_for_group_validation",row
        assert (row["train_leads"],row["train_captures"],row["holdout_leads"],row["holdout_captures"])==(100,12,80,10)
        assert row["group_reference_rate"]==.12 and row["holdout_rate"]==.125
        assert all(result[field] is False for field in ("individual_prediction","outreach_authorized","causality_proven","prospective_validation"))
        assert read(headers)["channels"]==[row]
        assert read(session(foreign))["channels"]==[]
        add_unknown()
        [unknown]=read(headers)["channels"]
        assert unknown["status"]=="abstain" and "ambiguous_capture_evidence" in unknown["reasons"]
        assert unknown["group_reference_rate"] is None and unknown["brier"] is None
        assert not calls
    print("GROUP_CALIBRATION_OWNER_OK")


if __name__=="__main__":
    _run()
