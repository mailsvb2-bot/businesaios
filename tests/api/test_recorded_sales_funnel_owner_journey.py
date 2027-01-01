"""Signed owner readback of recorded sales stages, isolated SQLite/PostgreSQL only."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_recorded_sales_funnel_signed_journey(tmp_path, backend):
    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev","ENV":"dev","RUN_MODE":"demo","STORAGE_BACKEND":"sqlite",
           "DATA_DIR":str(tmp_path),"BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),
           "RUNTIME_DIR":str(tmp_path/"runtime"),"TENANT_ID":"parent-tenant","BUSINESAIOS_ALLOW_NETWORK":"0",
           "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),"API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-funnel-proof",
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),"BAI_SALES_CENTER_SOURCES_ENABLED":"1",
           "BAI_CUSTOMER_CARD_SALES_ENABLED":"1","BAI_BUSINESS_ROLE_BINDINGS_ENABLED":"1","BAI_SALES_BUSINESS_SCOPE_REQUIRED":"1",
           "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if backend == "postgres":
        dsn = os.getenv("BAI_TEST_STAGE46_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage46 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1","bai_stage46","/bai_stage46_proof")
        from runtime.platform.postgres_migration_runner import apply_postgres_migrations
        apply_postgres_migrations(dsn)
        env.update(STORAGE_BACKEND="postgres",DATABASE_URL=dsn,POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=100)
    assert result.returncode == 0,result.stdout+result.stderr
    assert "RECORDED_SALES_FUNNEL_OWNER_OK" in result.stdout


def seed_recorded_sales(store, customers, *, tenant, business, actor, channel, subject_prefix, tag):
    """Same canonical inbound and reducer functions as the native sales path, no provider calls."""
    from application.business_flows import sales
    from application.business_flows.sales_inbound import record_message

    now = int(time.time()*1000)-1000
    facts, identities = [], {}
    def append(fact):
        fact = {**fact,"business_id":business,"tenant_id":tenant}
        facts.append(fact)
        store.append_event({"tenant_id":tenant,"event_type":"sales_pipeline@v1","user_id":actor,
                            "timestamp_ms":now,"payload":fact})
    for name in ("direct","normal","reopened"):
        subject = subject_prefix + {"direct":"1","normal":"2","reopened":"3"}[name]
        identity = customers.ensure_customer_identity(tenant_id=tenant,business_id=business,channel=channel,external_subject=subject,display_name="Fixture "+name,provider_account_id="fixture-"+channel)
        identities[name] = (identity.customer.customer_id, subject)
        lead = record_message(facts,channel=channel,subject=subject,name="Fixture "+name,source_ref="isolated",
            event_id=tag+"-"+name,text="Synthetic inquiry",ai_allowed=False,provider_account_id="fixture-"+channel,conversation_ref=subject)
        append(lead)
        lid = lead["lead_id"]
        events = ("paid",) if name=="direct" else ("need","qualified","offer","checkout","paid") if name=="normal" else ("need","qualified","declined")
        for event in events:
            append(sales.apply_event(sales.replay(facts),f"{lid} {event}"))
        if name=="reopened":
            append(sales.reopen(sales.replay(facts),lid))
            append(sales.apply_event(sales.replay(facts),f"{lid} declined"))
    if channel != "telegram":
        subject = identities["direct"][1]
        # Same provider subject, but another bot/account. This is a standalone lead,
        # not evidence that the selected CRM identity owns the second route.
        other = record_message(facts,channel=channel,subject=subject,name="Unbound other account",
            source_ref="isolated-other",event_id=tag+"-unbound",text="Synthetic unrelated note",ai_allowed=True,
            provider_account_id="fixture-other-account",conversation_ref="other-"+subject)
        append(other)
    return identities


def _run():
    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from core.growth.strategy.signals import build_signals
    from crm.customer_registry import CustomerRegistry
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from security.secret_vault import build_default_secret_vault

    surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"proof-claims.sqlite")
    org = OrganizationRegistry(event_store=store,idempotency_store=claims)
    customers = CustomerRegistry(event_store=store,idempotency_store=claims,pii_vault=build_default_secret_vault())
    tenant,business,actor = "tenant-stage46","business-a","owner-stage46"
    for bid in (business,"foreign"):
        org.create(tenant_id=tenant,business_id=bid,organization_id=bid,idempotency_key=bid)
        store.append_event({"tenant_id":tenant,"event_type":"admin_role_set","user_id":"root",
            "payload":{"business_id":bid,"target_user_id":actor,"role":"owner","enabled":True}})
    identity = seed_recorded_sales(store,customers,tenant=tenant,business=business,actor=actor,channel="telegram",subject_prefix="4600",tag="own")
    foreign = seed_recorded_sales(store,customers,tenant=tenant,business="foreign",actor=actor,channel="line",subject_prefix="U-fixture-4600",tag="foreign")
    keys = ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-funnel-proof"))
    owner = {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id=business,subject=actor)[1]}
    other = {"x-api-key":keys.issue_owner_session(tenant_id=tenant,business_id="foreign",subject=actor)[1]}
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        url = "/business-workspace/sales-sources"
        response = client.get(url,headers=owner)
        assert response.status_code==200 and response.headers["cache-control"]=="no-store",response.text
        actual = response.json()
        assert actual["business_id"]==business and not actual["write_actions_enabled"]
        funnel = actual["sources"][0]["funnel"]
        assert funnel["basis"]=="observed_stages" and (funnel["won"],funnel["lost"])==(2,1)
        assert funnel["reached"]["qualified"]==2 and funnel["reached"]["checkout"]==1
        assert funnel["stage_conversion"][-1] == {"from":"checkout","to":"won","reached":1,"base":1,"rate":1.0}
        assert funnel["loss_stages"]["engaged"]==1 and funnel["loss_stages"]["qualified"]==0
        strategy = build_signals(store,tenant_id=tenant,business_id=business).sales_funnel
        assert strategy["loss_stages"]==funnel["loss_stages"] and strategy["total"]["checkout"]==1
        assert strategy["total"]["qualified"]==2 and strategy["by_source"][0]["source"]=="telegram"
        assert client.get(url,headers=other).json()["business_id"]=="foreign"
        customer_url = "/business-workspace/customers?customer_id="
        card = client.get(customer_url+identity["direct"][0],headers=owner)
        assert card.status_code==200,card.text
        (lead,) = card.json()["sales"]["leads"]
        assert lead["recorded_result"]=="won" and lead["confirmed_result"] is None
        assert client.get(customer_url+foreign["direct"][0],headers=owner).status_code==404
        foreign_card = client.get(customer_url+foreign["direct"][0],headers=other)
        assert foreign_card.status_code == 200 and len(foreign_card.json()["sales"]["leads"]) == 1
        assert "Unbound other account" not in foreign_card.text and "Synthetic unrelated note" not in foreign_card.text
        other_funnel = client.get(url,headers=other).json()["sources"][0]["funnel"]
        assert other_funnel["open"] == 1  # it remains in standalone sales, not this customer's card
        assert client.get(customer_url+identity["direct"][0],headers=other).status_code==404
        sent = []
        def send(**kw):
            sent.append(kw)
            return {"ok":True,"router_evidence":{"source":"telegram","message_id":1}}
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex,correlation_id=uuid4().hex))
        result = handle_business_ops_summary({"tenant_id":tenant,"business_id":business,"user_id":actor,
            "op":"cockpit","arg":"cpm:customer:"+identity["direct"][1]},SimpleNamespace(send_message=send),env,event_store=store)
        assert result["ok"] and "платёж не проверен" in sent[-1]["text"]
        assert "Подтверждённый результат: оплата получена" not in sent[-1]["text"]
    print("RECORDED_SALES_FUNNEL_OWNER_OK")


if __name__=="__main__":
    _run()
