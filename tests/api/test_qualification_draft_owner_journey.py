"""Actual signed command -> canonical durable DRAFT, with synthetic PSP proof only."""
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def test_qualification_draft_owner_journey(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env = {**_clean_test_environment(), "APP_ENV":"dev", "BAI_LEAD_WORK_ENABLED":"1", "STORAGE_BACKEND":"sqlite", "DATA_DIR":str(tmp_path),
           "BUSINESAIOS_DATA_DIR":str(tmp_path), "BUSINESAIOS_HOME":str(tmp_path/"home"), "RUNTIME_DIR":str(tmp_path/"runtime"),
           "TENANT_ID":"parent-tenant", "ENV":"dev", "RUN_MODE":"demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper", "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"), "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "QUALIFICATION_DRAFT_JOURNEY_VERIFIED" in result.stdout


def _run():
    from fastapi.testclient import TestClient

    from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
    from application.organization.registry import OrganizationRegistry
    from billing.payment_provider_contract import PaymentCheckoutSession
    from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
    from bootstrap.platform_boot_surface import build_platform_boot_surface
    from core.experiments.repositories.event_store_repository import EventStoreExperimentRepository, plan_fingerprint
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime import executor_api_support
    from tests.integration.api.test_phase18_commercial_context_journey import _build

    proofs, provider_calls, reversed_ids = {}, [], set()
    def create(request):
        ref = request.metadata["order_id"]
        provider_calls.append("checkout")
        return PaymentCheckoutSession(tenant_id=request.tenant_id, provider_name="sandbox", external_reference=ref,
            checkout_url="https://sandbox.example/checkout", status="pending", amount_minor=request.amount_minor, currency=request.currency)
    def lookup(**kwargs):
        provider_calls.append("lookup")
        return proofs[kwargs["external_reference"]]
    adapter, verifier = SimpleNamespace(create_checkout=create), SimpleNamespace(fetch_settlement_evidence=lookup)
    original = executor_api_support.build_canonical_program_commerce
    composition = []
    def commerce(**kwargs):
        result = original(**{**kwargs, "commercial_payment_adapter":adapter,"commercial_payment_verifier":verifier,
                           "commercial_reversal_reader":lambda **scope: scope["order_id"] in reversed_ids,"commercial_merchant_id":"merchant"})
        composition.append(result)
        return result
    with patch.object(executor_api_support, "build_canonical_program_commerce", commerce):
        surface = build_platform_boot_surface()
    store = surface.dependency_container.canonical_business_event_store()
    claims = SQLiteIdempotencyStore(Path(os.environ["DATA_DIR"])/"qualification-claims.sqlite")
    org = OrganizationRegistry(event_store=store,idempotency_store=claims)
    actor = "owner"
    for business in ("business-a","foreign"):
        org.create(tenant_id="tenant-a",business_id=business,organization_id=business,idempotency_key=business)
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin",
            "payload":{"target_user_id":actor,"role":"owner","business_id":business,"enabled":True}})
    now, day = int(time.time()*1000), 86_400_000
    with patch("time.time", return_value=(now-75*day)/1000):
        with patch("tests.integration.api.test_phase18_commercial_context_journey.InMemorySecretVault", return_value=composition[-1][1].customers._pii):
            ctx = _build(store, verified_ingress=True)
        # Seed the same durable order repository read by the full boot workspace.
        ctx["purchase"].orders = composition[-1][1].orders
        scope = ctx["scope"]
        def make_lead(i):
            customer = ctx["customers"].ensure_customer_identity(**scope,channel="telegram",external_subject=f"contact-{i}").customer
            conversation = ctx["conversations"].ensure_ingress(**scope,customer_id=customer.customer_id,channel="telegram",
                route_ref=f"chat:{i}",contact_id=f"msg:{i}")
            return ctx["leads"].create(**scope,lead_id=f"lead-{i}",idempotency_key=f"lead-{i}",customer_id=customer.customer_id,
                conversation_id=conversation.conversation_id,channel="telegram",status="new")
        old = [ctx["lead"]] + [make_lead(i) for i in range(1,20)]
    with patch("time.time",return_value=(now-45*day)/1000):
        recent = [make_lead(i) for i in range(20,30)]
    checkout = CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],payment_adapter=adapter,event_store=store,idempotency_store=ctx["claims"])
    settlement = CommercialSettlementReconciler(purchases=ctx["purchase"],checkouts=checkout,payment_verifier=verifier,configured_merchant_id="merchant")
    def purchase(lead,key,age,verified=True,currency="RUB"):
        with patch("time.time",return_value=(now-age*day)/1000):
            order=ctx["purchase"].prepare_purchase(**scope,lead_id=lead.lead_id,customer_id=lead.customer_id,
                program_id=ctx["published"]["id"],offer_id="verified",idempotency_key=key,currency=currency)
            if verified:
                opened=checkout.open_checkout(**scope,order_id=order.order_id)
                proofs[opened.external_reference]=ProviderSettlementEvidence(provider_name="sandbox",merchant_id="merchant",external_reference=opened.external_reference,
                    order_id=order.order_id,invoice_id=order.invoice_id,**scope,currency=order.currency,amount_minor=order.amount_minor,status="succeeded",evidence_id=key)
                assert settlement.reconcile(**scope,order_id=order.order_id).provider_verified
            else:
                ctx["invoices"].record_payment(**scope,invoice_id=order.invoice_id,amount_minor=order.amount_minor,idempotency_key=key)
            return order
    old_order=purchase(old[0],"verified-old",65)
    purchase(recent[0],"verified-recent",25)
    keys=ApiKeyPolicy(store=PersistentApiKeyStore(pepper="isolated-proof-pepper"))
    def session(business):
        return {"x-api-key":keys.issue_owner_session(tenant_id="tenant-a",business_id=business,subject=actor)[1]}
    headers=session("business-a")
    foreign=session("foreign")
    base="/business-workspace/commercial"
    with TestClient(surface.http_app,base_url="https://testserver") as client:
        metrics=client.get(base+"/funnel-metrics",headers=headers)
        assert metrics.status_code == 200, metrics.text
        assert metrics.json()["order_review_by_blocker"] == {}
        due_lead = old[0]
        ctx["leads"].record_work(**scope, lead_id=due_lead.lead_id, actor_id=actor, idempotency_key="stage7-due",
            next_contact_at_ms=1, status="qualified")
        due = client.get(base+"/funnel-metrics", headers=headers).json()
        assert due["overdue_lead_review"] == [{"lead_id":due_lead.lead_id, "stage":"qualified", "channel":"telegram",
            "due_at_ms":1, "origin_status":"verified_first_party", "product_refs_from_orders":[{"kind":"program","id":ctx["published"]["id"]}],
            "review_only":True, "outreach_authorized":False}]
        assert client.get(base+"/funnel-metrics",headers=foreign).json()["overdue_lead_review"] == []
        assert client.get(base+"/leads/"+due_lead.lead_id+"/context",headers=headers).status_code==200
        assert client.get(base+"/leads/"+due_lead.lead_id+"/context",headers=foreign).status_code==404
        import json
        command={"action_type":"sales_pipeline@v1","payload":{**scope,"user_id":actor,"channel":"web","op":"crm_next",
            "arg":json.dumps({"lead_id":due_lead.lead_id,"next_contact_at_ms":now+day})}}
        command_headers={**headers,"x-action-id":"stage7-owner-reschedule","x-idempotency-key":"stage7-owner-reschedule"}
        moved=client.post("/actions/execute",json=command,headers=command_headers)
        assert moved.status_code==200 and moved.json()["status"] in {"ok","verified"}, moved.text
        assert client.get(base+"/funnel-metrics",headers=headers).json()["overdue_lead_review"] == []
        assert ctx["leads"].get(**scope,lead_id=due_lead.lead_id).next_contact_at_ms==now+day
        assert client.post("/actions/execute",json=command,headers=command_headers).json()==moved.json()
        [proposal]=metrics.json()["buyer_qualification"]["experiment_proposals"]
        payload={**proposal["payload"],"draft_only":True}
        body={"action_type":"create_experiment@v1","payload":payload}
        key="qualification-draft-"+payload["metadata"]["historical_cohort_fingerprint"]
        auth={**headers,"x-action-id":key,"x-idempotency-key":key}
        before=list(provider_calls)
        assert client.get(base+"/qualification-experiments",headers=headers).json()["experiments"] == []
        assert client.post("/actions/execute",json={**body,"payload":{**payload,"subject_key":"customer"}},headers=auth).status_code == 409
        assert client.post("/actions/execute",json=body,headers=foreign).status_code == 403
        created=client.post("/actions/execute",json=body,headers=auth)
        assert created.status_code == 200 and created.json()["status"] == "verified", created.text
        details=created.json()["details"]
        assert details["experiment_id"]==payload["experiment_id"] and details["experiment_status"]=="draft"
        assert client.post("/actions/execute",json=body,headers=auth).json()==created.json()
        [saved]=client.get(base+"/qualification-experiments",headers=session("business-a")).json()["experiments"]
        repo=EventStoreExperimentRepository(store,**scope)
        plan=repo.get(payload["experiment_id"])
        assert saved["plan_fingerprint"]==details["plan_fingerprint"]==plan_fingerprint(plan)
        assert saved["current_cohort"] is True
        assert saved["name"]==payload["name"] and saved["hypothesis"]==payload["hypothesis"]
        assert saved["subject_key"]==payload["subject_key"] and saved["audience_key"]==payload["audience_key"]
        assert saved["minimum_sample_size"]==100 and saved["duration_days"]==60
        assert saved["sample_basis"]=="operational_floor_not_power_calculation"
        assert saved["overlap_keys"]==payload["overlap_keys"]
        assert [{k:v[k] for k in ("name","role","traffic_share")} for v in saved["variants"]]==payload["variants"]
        assert saved["metrics"]==[{"metric_key":payload["primary_metric"],"direction":"increase",
                                  "minimum_detectable_effect":0.0,"guardrail":False}]
        assert saved["assignment_count"]==saved["result_count"]==0
        assert plan.owner==actor and plan.subject_key=="lead" and plan.audience_key=="telegram" and plan.status.value=="draft"
        assert [x.name for x in plan.variants]==[x["name"] for x in payload["variants"]]
        assert client.get(base+"/qualification-experiments",headers=foreign).json()["experiments"]==[]
        assert client.get(base+"/qualification-experiments").status_code==401
        assert len(list(store.iter_events(tenant_id="tenant-a",event_type="experiment.state_changed@v1")))==1
        assert not list(store.iter_events(tenant_id="tenant-a",event_type="experiment.assignment_recorded@v1"))
        assert provider_calls==before
        assert saved["owned_by_session"] is True and saved["discard_receipt"] is None
        with patch("time.time",return_value=(now-45*day)/1000):
            make_lead(30)
        [next_proposal]=client.get(base+"/funnel-metrics",headers=headers).json()["buyer_qualification"]["experiment_proposals"]
        next_payload={**next_proposal["payload"],"draft_only":True}
        assert next_payload["experiment_id"] != payload["experiment_id"]
        blocked_key="qualification-draft-"+next_payload["metadata"]["historical_cohort_fingerprint"]
        blocked_headers={**headers,"x-action-id":blocked_key,"x-idempotency-key":blocked_key}
        assert client.post("/actions/execute",json={**body,"payload":next_payload},headers=blocked_headers).json()["status"]!="verified"
        discard={"action_type":"discard_experiment_draft@v1","payload":{**scope,"experiment_id":plan.experiment_id,
            "expected_plan_fingerprint":saved["plan_fingerprint"],"confirmed_discard":True}}
        dk="qualification-discard-"+saved["plan_fingerprint"]
        dauth={**headers,"x-action-id":dk,"x-idempotency-key":dk}
        assert client.post("/actions/execute",json={**discard,"payload":{**discard["payload"],"confirmed_discard":False}},headers=dauth).status_code==403
        assert client.post("/actions/execute",json=discard,headers=foreign).status_code==403
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin",
            "payload":{"target_user_id":"co-owner","role":"owner","business_id":"business-a","enabled":True}})
        co={"x-api-key":keys.issue_owner_session(tenant_id="tenant-a",business_id="business-a",subject="co-owner")[1],
            "x-action-id":"co-owner-discard","x-idempotency-key":"co-owner-discard"}
        assert client.get(base+"/qualification-experiments",headers=co).json()["experiments"][0]["owned_by_session"] is False
        assert client.post("/actions/execute",json=discard,headers=co).json()["status"]!="verified"
        wrong={**discard,"payload":{**discard["payload"],"expected_plan_fingerprint":"0"*64}}
        assert client.post("/actions/execute",json=wrong,headers={**headers,"x-action-id":"wrong-discard","x-idempotency-key":"wrong-discard"}).json()["status"]!="verified"
        assert len(list(store.iter_events(tenant_id="tenant-a",event_type="experiment.state_changed@v1")))==1
        cancelled=client.post("/actions/execute",json=discard,headers=dauth)
        assert cancelled.status_code==200 and cancelled.json()["status"]=="verified", cancelled.text
        cd=cancelled.json()["details"]
        assert cd["experiment_status"]=="discarded" and cd["experiment_id"]==plan.experiment_id
        assert client.post("/actions/execute",json=discard,headers=dauth).json()==cancelled.json()
        [retired]=client.get(base+"/qualification-experiments",headers=headers).json()["experiments"]
        assert retired["status"]=="discarded" and retired["current_cohort"] is False
        assert retired["plan_fingerprint"]==cd["plan_fingerprint"]!=saved["plan_fingerprint"]
        assert retired["discard_receipt"]=={"expected_plan_fingerprint":saved["plan_fingerprint"],
            "decision_id":cd["decision_id"],"correlation_id":cd["correlation_id"]}
        assert retired["assignment_count"]==retired["result_count"]==0 and retired["variants"]==saved["variants"]
        assert repo.discard_receipt(plan.experiment_id)["actor_id"]==actor
        resumed_key=blocked_key+"-after-discard-1"
        resumed_headers={**headers,"x-action-id":resumed_key,"x-idempotency-key":resumed_key}
        resumed=client.post("/actions/execute",json={**body,"payload":next_payload},headers=resumed_headers)
        assert resumed.status_code==200 and resumed.json()["status"]=="verified", resumed.text
        assert len(list(store.iter_events(tenant_id="tenant-a",event_type="experiment.state_changed@v1")))==3
        assert provider_calls==before
        purchase(recent[1],"unknown-money",20,False)
        review=client.get(base+"/funnel-metrics",headers=headers).json()["order_review_by_blocker"]
        assert list(review)==["payment_unverified"] and len(review["payment_unverified"]["order_ids"])==1
        assert review["payment_unverified"]["verified_minor_by_currency"]=={}
        assert client.get(base+"/funnel-metrics",headers=foreign).json()["order_review_by_blocker"]=={}
        assert client.post("/actions/execute",json=body,headers=auth).status_code==409
        persisted=client.get(base+"/qualification-experiments",headers=session("business-a")).json()["experiments"]
        assert len(persisted)==2 and all(not row["current_cohort"] for row in persisted)
        assert next(row for row in persisted if row["experiment_id"]==plan.experiment_id)==retired
        # The canonical priced_offer defines XTR as a whole unit, unlike RUB.
        from core.offers.offer_types import OfferSummary
        stars_catalog=SimpleNamespace(resolve=lambda *,key: SimpleNamespace(id="catalog@v1",list_offers=lambda: [
            OfferSummary(offer_id="verified",title="Published",base_price_rub=400,
                         meta={"program_id":key.product_id,"business_id":key.business_id,"price_stars":137})]))
        with patch.object(ctx["purchase"],"offers",stars_catalog):
            stars=purchase(recent[2],"verified-stars",20,currency="XTR")
        reversed_ids.update((old_order.order_id,stars.order_id))
        mixed=client.get(base+"/funnel-metrics",headers=headers).json()["order_review_by_blocker"]
        assert set(mixed["payment_reversed_or_disputed"]["order_ids"]) == {old_order.order_id,stars.order_id}
        assert mixed["payment_reversed_or_disputed"]["verified_minor_by_currency"] == {"RUB":old_order.amount_minor,"XTR":137}
        assert mixed["payment_unverified"]["verified_minor_by_currency"] == {}
        store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin",
            "payload":{"target_user_id":actor,"role":"owner","business_id":"business-a","enabled":False}})
        assert client.get(base+"/qualification-experiments",headers=headers).status_code==403
        assert client.get(base+"/funnel-metrics",headers=headers).status_code==403
        assert client.get(base+"/leads/"+due_lead.lead_id+"/context",headers=headers).status_code==403
    print("QUALIFICATION_DRAFT_JOURNEY_VERIFIED")


if __name__=="__main__":
    _run()
