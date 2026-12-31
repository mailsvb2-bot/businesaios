"""Actual signed local cost declaration, canonical synthetic PSP/fulfilment, no money movement."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_owner_cost_statement_signed_journey(tmp_path, backend):
    _run_isolated(tmp_path,backend)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_owner_cost_inventory_signed_journey(tmp_path, backend):
    _run_isolated(tmp_path,backend,inventory=True)


def _run_isolated(tmp_path,backend,inventory=False):
    env={**_clean_test_environment(tmp_path),"APP_ENV":"dev","STORAGE_BACKEND":"sqlite","DATA_DIR":str(tmp_path),
        "BUSINESAIOS_DATA_DIR":str(tmp_path),"BUSINESAIOS_HOME":str(tmp_path/"home"),"RUNTIME_DIR":str(tmp_path/"runtime"),
        "TENANT_ID":"parent-tenant","ENV":"dev","RUN_MODE":"demo","BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
        "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-cost-proof","BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
        "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"),"BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
        "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if inventory:
        env["STAGE_COST_INVENTORY_PROOF"]="1"
    if backend=="postgres":
        dsn=os.getenv("BAI_TEST_STAGE37_POSTGRES_DSN")
        if not dsn: pytest.skip("isolated stage37 PostgreSQL DSN not supplied")
        parsed=urlparse(dsn)
        assert parsed.hostname=="127.0.0.1" and parsed.username=="bai_stage37" and parsed.path=="/bai_stage37_proof"
        env.update(STORAGE_BACKEND="postgres",POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result=subprocess.run([sys.executable,__file__],env=env,capture_output=True,text=True,timeout=100)
    assert result.returncode==0,result.stdout+result.stderr
    assert ("OWNER_COST_INVENTORY_VERIFIED" if inventory else "OWNER_COST_STATEMENT_VERIFIED") in result.stdout


def build_cost_proof_fixture():
    from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
    from application.expense import ExpenseRegistry
    from application.organization.registry import OrganizationRegistry
    from billing.payment_provider_contract import PaymentCheckoutSession
    from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime import executor_api_support
    from tests.integration.api.test_phase18_commercial_context_journey import _build

    proofs,calls,reversed_ids={},[],set()
    def create(req):
        calls.append("checkout")
        return PaymentCheckoutSession(tenant_id=req.tenant_id,provider_name="sandbox",external_reference=req.metadata["order_id"],checkout_url="https://sandbox.example/checkout",status="pending",amount_minor=req.amount_minor,currency=req.currency)
    def lookup(**kw):
        calls.append("lookup")
        return proofs[kw["external_reference"]]
    adapter,verifier=SimpleNamespace(create_checkout=create),SimpleNamespace(fetch_settlement_evidence=lookup)
    build=executor_api_support.build_canonical_program_commerce
    composition=[]
    def commerce(**kw):
        result=build(**{**kw,"commercial_payment_adapter":adapter,"commercial_payment_verifier":verifier,"commercial_reversal_reader":lambda **s:s["order_id"] in reversed_ids,"commercial_merchant_id":"merchant"})
        composition.append(result)
        return result
    with patch.object(executor_api_support,"build_canonical_program_commerce",commerce): surface=build_platform_boot_surface()
    store=surface.dependency_container.canonical_business_event_store()
    claims=SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"cost-claims.sqlite")
    org=OrganizationRegistry(event_store=store,idempotency_store=claims)
    actor="owner"
    for business in ("business-a","foreign"):
        org.create(tenant_id="tenant-a",business_id=business,organization_id=business,idempotency_key=business)
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":actor,"role":"owner","business_id":business,"enabled":True}})
    with patch("tests.integration.api.test_phase18_commercial_context_journey.InMemorySecretVault",return_value=composition[-1][1].customers._pii): ctx=_build(store,verified_ingress=True)
    programs,purchases,_,_,_=composition[-1]
    ctx["purchase"].orders=purchases.orders
    scope=ctx["scope"]
    checkout=CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],payment_adapter=adapter,event_store=store,idempotency_store=claims)
    settlement=CommercialSettlementReconciler(purchases=ctx["purchase"],checkouts=checkout,payment_verifier=verifier,configured_merchant_id="merchant")
    def purchase(lead,key):
        order=ctx["purchase"].prepare_purchase(**scope,lead_id=lead.lead_id,customer_id=lead.customer_id,program_id=ctx["published"]["id"],offer_id="verified",idempotency_key=key)
        opened=checkout.open_checkout(**scope,order_id=order.order_id)
        proofs[opened.external_reference]=ProviderSettlementEvidence(provider_name="sandbox",merchant_id="merchant",external_reference=opened.external_reference,order_id=order.order_id,invoice_id=order.invoice_id,**scope,currency=order.currency,amount_minor=order.amount_minor,status="succeeded",evidence_id=key)
        assert settlement.reconcile(**scope,order_id=order.order_id).provider_verified
        enrollment=programs.enroll_customer(**scope,actor_id=actor,program_id=ctx["published"]["id"],customer_id=lead.customer_id)
        lesson=dict(**scope,program_id=ctx["published"]["id"],enrollment_id=enrollment["id"],lesson_position=1)
        stamp=enrollment["enrolled_at_ms"]+1
        programs.record_provider_acceptance(**lesson,provider_key="telegram",approval_id="approval-"+key,decision_id="send-"+key,provider_message_id="provider-"+key,history_id="history-"+key,recorded_at_ms=stamp)
        programs.record_lesson_completion(**lesson,attested_by=actor,decision_id="completed-"+key,recorded_at_ms=stamp+1)
        return order
    order=purchase(ctx["lead"],"cost-paid")
    registry=ExpenseRegistry(event_store=store,idempotency_store=claims)
    existing=registry.record(**scope,expense_id="existing-marketing",idempotency_key="existing-marketing",amount="10",currency="RUB",category="marketing",incurred_at_ms=int(time.time()*1000))
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-cost-proof"))
    headers={"x-api-key":keys.issue_owner_session(tenant_id="tenant-a",business_id="business-a",subject=actor)[1]}
    foreign={"x-api-key":keys.issue_owner_session(tenant_id="tenant-a",business_id="foreign",subject=actor)[1]}
    return SimpleNamespace(**locals())


def seed_cost_inventory(f):
    """Tail of a real recorded inventory, including non-admissible and foreign records."""
    now=int(time.time()*1000)
    for i in range(104):
        eid=f"a-inventory-{i:03d}"
        f.registry.record(**f.scope,expense_id=eid,idempotency_key=eid,amount="1",currency="XTR" if i==0 else "RUB",category="marketing",incurred_at_ms=now)
    for eid,amount,category,incurred in (("a-future","1","marketing",now+86400000),("a-fraction","0.001","marketing",now),("a-tax","2","tax",now),("z-tail-extra","13","marketing",now)):
        f.registry.record(**f.scope,expense_id=eid,idempotency_key=eid,amount=amount,currency="RUB",category=category,incurred_at_ms=incurred)
    f.registry.record(tenant_id=f.scope["tenant_id"],business_id="foreign",expense_id="foreign-inventory",idempotency_key="foreign-inventory",amount="99",currency="RUB",category="marketing",incurred_at_ms=now)


def _run():
    from fastapi.testclient import TestClient

    f=build_cost_proof_fixture()
    inventory=os.environ.get("STAGE_COST_INVENTORY_PROOF")=="1"
    if inventory:
        seed_cost_inventory(f)
    surface,store,scope,actor,order,registry,headers,foreign,reversed_ids,calls,existing=(f.surface,f.store,f.scope,f.actor,f.order,f.registry,f.headers,f.foreign,f.reversed_ids,f.calls,f.existing)
    url="/business-workspace/commercial/orders/"+order.order_id+"/attribution"
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        def view(query=""):
            response=client.get(url+query,headers=headers)
            assert response.status_code==200,response.text
            body=response.json()["payload"]
            assert body["financial_evidence"]["profit_minor"] is None and not body["owner_cost_statement"]["independent_profit_verified"]
            return body["owner_cost_statement"]
        def signed(req,key,auth=headers):
            return client.post("/actions/execute",json={"action_type":"business_admin@v1","payload":{**scope,"user_id":actor,"channel":"web","op":"order_cost_statement","arg":json.dumps(req)}},headers={**auth,"x-action-id":key,"x-idempotency-key":key})
        if inventory:
            baseline=view()
            assert len(baseline["available_expenses"])==100 and existing.expense_id not in {e["expense_id"] for e in baseline["available_expenses"]}
            first=view("?expense_kind=acquisition&expense_page=0")
            second=view("?expense_kind=acquisition&expense_page=1")
            assert first["expense_catalog"]["total"]==105 and first["expense_catalog"]["revision"]==second["expense_catalog"]["revision"]
            assert len(first["available_expenses"])==100 and len(second["available_expenses"])==5
            assert all(e["category"]=="marketing" and e["currency"]=="RUB" for e in first["available_expenses"]+second["available_expenses"])
            assert existing.expense_id in {e["expense_id"] for e in second["available_expenses"]}
            selected=view("?expense_ids=existing-marketing&expense_ids=a-inventory-000&expense_ids=a-future&expense_ids=a-fraction&expense_ids=foreign-inventory")
            assert selected["expense_selection"]==[{"expense_id":"existing-marketing","category":"marketing","amount":"10","currency":"RUB"}]
            assert client.get(url+"?expense_kind=other&expense_page=0",headers=foreign).status_code==404
            assert client.get(url+"?expense_kind=unknown",headers=headers).status_code==422
            registry.void(**scope,expense_id="a-inventory-001",idempotency_key="inventory-void-first")
            changed=view("?expense_kind=acquisition&expense_page=1")
            assert changed["expense_catalog"]["revision"]!=first["expense_catalog"]["revision"] and changed["expense_catalog"]["total"]==104
            count=len(registry.list_for_business(**scope))
            req={"order_id":order.order_id,"anchor":baseline["anchor"],"expected_statement_id":None,"confirmed":True,"costs":{**dict.fromkeys(("acquisition","fulfilment","psp_fee","tax","overhead","other"),[]),"acquisition":[{"expense_id":existing.expense_id}]}}
            result=signed(req,"tail-cost")
            assert result.status_code==200 and result.json()["status"]=="verified",result.text
            assert signed(req,"tail-cost").json()==result.json()
            after=view("?expense_ids=existing-marketing")
            assert after["owner_cost_minor"]==1000 and after["owner_attested_contribution_minor"]==order.amount_minor-1000
            assert after["expense_selection"]==selected["expense_selection"] and len(registry.list_for_business(**scope))==count
            assert calls==["checkout","lookup"]
            print("OWNER_COST_INVENTORY_VERIFIED")
            return
        base=view();assert base["anchor"] and base["statement_id"] is None and base["owner_attested_contribution_minor"] is None
        assert base["available_expenses"]==[{"expense_id":"existing-marketing","category":"marketing","amount":"10","currency":"RUB"}]
        req={"order_id":order.order_id,"anchor":base["anchor"],"expected_statement_id":None,"confirmed":True,"costs":{"acquisition":[{"expense_id":existing.expense_id}],"fulfilment":[{"receipt_ref":"actual-doc-1","amount_minor":5000}],"psp_fee":None,"tax":[],"overhead":[],"other":[]}}
        assert signed(req,"foreign-cost",foreign).status_code==403
        result=signed(req,"cost-partial")
        assert result.status_code==200 and result.json()["status"]=="verified",result.text
        partial=view();assert partial["statement_id"]==result.json()["details"]["cost_statement_id"] and partial["inputs"]["psp_fee"] is None and partial["owner_cost_minor"] is None
        assert signed(req,"cost-partial").json()==result.json()
        req2={**req,"expected_statement_id":partial["statement_id"],"costs":{**req["costs"],"fulfilment":[{"expense_id":partial["inputs"]["fulfilment"][0]["expense_id"]}],"psp_fee":[]}}
        result2=signed(req2,"cost-complete");assert result2.status_code==200 and result2.json()["status"]=="verified",result2.text
        full=view();assert full["owner_cost_minor"]==6000 and full["owner_attested_contribution_minor"]==order.amount_minor-6000 and full["inputs"]["psp_fee"]==[]
        stale=signed(req,"cost-stale");assert stale.status_code!=200 or stale.json()["status"]!="verified"
        assert len(registry.list_for_business(**scope))==2 and calls==["checkout","lookup"]
        reversed_ids.add(order.order_id);reversed_view=view();assert reversed_view["owner_cost_minor"]==6000 and reversed_view["owner_attested_contribution_minor"] is None
        registry.void(**scope,expense_id=existing.expense_id,idempotency_key="void-marketing")
        assert view()["owner_cost_minor"] is None and view()["owner_attested_contribution_minor"] is None
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":actor,"role":"owner","business_id":"business-a","enabled":False}})
        assert signed(req2,"cost-complete").status_code==403
        assert client.get(url,headers=headers).status_code==403
        assert calls==["checkout","lookup"]
    print("OWNER_COST_STATEMENT_VERIFIED")


if __name__=="__main__": _run()
