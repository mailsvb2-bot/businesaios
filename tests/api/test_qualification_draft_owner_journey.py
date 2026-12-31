"""Actual signed command -> canonical durable DRAFT, with synthetic PSP proof only."""
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def _run_isolated(tmp_path, mature=False, dsn=None, growth_work=False, late_proof=False, repeat_proof=False):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    env = {**_clean_test_environment(tmp_path), "APP_ENV":"dev", "BAI_LEAD_WORK_ENABLED":"1", "STORAGE_BACKEND":"sqlite", "DATA_DIR":str(tmp_path),
           "BUSINESAIOS_DATA_DIR":str(tmp_path), "BUSINESAIOS_HOME":str(tmp_path/"home"), "RUNTIME_DIR":str(tmp_path/"runtime"),
           "TENANT_ID":"parent-tenant", "ENV":"dev", "RUN_MODE":"demo", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH":str(tmp_path/"master.key"),
           "API_CONTROL_PLANE_API_KEY_PEPPER":"isolated-proof-pepper", "BUSINESAIOS_API_IDEMPOTENCY_PATH":str(tmp_path/"api-idem.db"),
           "BUSINESAIOS_API_KEY_STORE_PATH":str(tmp_path/"keys.json"), "BUSINESAIOS_TENANT_REGISTRY_PATH":str(tmp_path/"tenants.json"),
           "PYTHONPATH":str(Path(__file__).resolve().parents[2])}
    if late_proof:
        env["STAGE1105_LATE_QUALIFICATION_PROOF"]="1"
    if repeat_proof:
        env["STAGE_REPEAT_CAPTURE_PROOF"]="1"
        if os.getenv("BAI_REPEAT_BROWSER_ROOT"):
            env.update({k:os.environ[k] for k in ("BAI_REPEAT_BROWSER_ROOT","PW_MODULE","PROOF_CHROMIUM","PROOF_TLS_PIN")})
    if mature:
        env["STAGE35_MATURE_ADVISORY_PROOF"]="1"
    if growth_work:
        env["STAGE36_GROWTH_WORK_PROOF"]="1"
        if os.getenv("BAI_GROWTH_WORK_BROWSER_ROOT"):
            env.update({k:os.environ[k] for k in ("PW_MODULE","PROOF_CHROMIUM","PROOF_TLS_PIN")})
            env["BAI_REPEAT_BROWSER_ROOT"]=os.environ["BAI_GROWTH_WORK_BROWSER_ROOT"]
    if dsn:
        from urllib.parse import urlparse
        parsed=urlparse(dsn)
        assert parsed.hostname=="127.0.0.1" and (parsed.username,parsed.path) in {("bai_stage35","/bai_stage35_proof"),("bai_stage35","/bai_stage35_proof_final"),("bai_stage36","/bai_stage36_proof")}
        env.update(STORAGE_BACKEND="postgres",POSTGRES_DSN=dsn,BUSINESAIOS_ENABLE_POSTGRES_EVENT_STORE="1")
    result = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, timeout=150 if env.get("BAI_REPEAT_BROWSER_ROOT") else 100)
    assert result.returncode == 0, result.stdout + result.stderr
    if env.get("BAI_REPEAT_BROWSER_ROOT"):
        print(result.stdout)
    assert ("REPEAT_CAPTURE_OWNER_JOURNEY_VERIFIED" if repeat_proof else "LATE_QUALIFICATION_PROOF_BLOCKED" if late_proof else "MATURE_GROWTH_WORK_VERIFIED" if growth_work else "MATURE_GROWTH_ADVISORY_VERIFIED" if mature else "QUALIFICATION_DRAFT_JOURNEY_VERIFIED") in result.stdout

def test_qualification_draft_owner_journey(tmp_path):
    _run_isolated(tmp_path)

def test_repeat_capture_owner_journey(tmp_path):
    _run_isolated(tmp_path,repeat_proof=True)


def test_repeat_capture_owner_journey_postgres(tmp_path):
    import pytest
    dsn=os.getenv("BAI_TEST_STAGE35_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated stage35 PostgreSQL DSN not supplied")
    _run_isolated(tmp_path,repeat_proof=True,dsn=dsn)


def test_late_qualification_proof_blocks_stale_draft(tmp_path):
    _run_isolated(tmp_path,late_proof=True)

def test_late_qualification_proof_blocks_stale_draft_postgres(tmp_path):
    import pytest
    dsn=os.getenv("BAI_TEST_STAGE35_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated stage35 PostgreSQL DSN not supplied")
    _run_isolated(tmp_path,late_proof=True,dsn=dsn)

def test_mature_growth_owner_journey(tmp_path):
    _run_isolated(tmp_path, mature=True)

def test_mature_growth_owner_journey_postgres(tmp_path):
    import pytest
    dsn=os.getenv("BAI_TEST_STAGE35_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated stage35 PostgreSQL DSN not supplied")
    _run_isolated(tmp_path,mature=True,dsn=dsn)


def test_mature_growth_followup_owner_journey(tmp_path):
    _run_isolated(tmp_path,mature=True,growth_work=True)

def test_mature_growth_followup_owner_journey_postgres(tmp_path):
    import pytest
    dsn=os.getenv("BAI_TEST_STAGE36_POSTGRES_DSN")
    if not dsn:
        pytest.skip("isolated stage36 PostgreSQL DSN not supplied")
    _run_isolated(tmp_path,mature=True,dsn=dsn,growth_work=True)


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
    # Explicit historical qualification evidence, not inferred from later orders or current status.
    for lead, age in ((old[0],70),(old[1],70),(recent[0],40),(recent[1],40)):
        ctx["leads"].record_work(**scope, lead_id=lead.lead_id, actor_id=actor, idempotency_key="mature-q-"+lead.lead_id,
            status="qualified", occurred_at_ms=now-age*day)
    checkout = CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],payment_adapter=adapter,event_store=store,idempotency_store=ctx["claims"])
    settlement = CommercialSettlementReconciler(purchases=ctx["purchase"],checkouts=checkout,payment_verifier=verifier,configured_merchant_id="merchant")
    def purchase(lead,key,age,verified=True,currency="RUB"):
        from contextlib import nullcontext
        with (patch("time.time",return_value=(now-age*day)/1000) if age is not None else nullcontext()):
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
    from application.business_flows.partners import parse_partner
    partner = parse_partner("Test referral | services | 10 | opted_in |")
    def partner_event(event_type, at, payload):
        store.append_event({"tenant_id":scope["tenant_id"],"event_type":event_type,
            "user_id":"123","timestamp_ms":at,"payload":{**scope,**payload}})
    visit_at = now-70*day
    partner_event("partners@v1",visit_at-1,partner)
    visit = dict(step="partner_referral_opened",partner_id=partner["partner_id"],customer_id="123",
        crm_customer_id=old[0].customer_id,crm_lead_id=old[0].lead_id)
    partner_event("bookings@v1",visit_at,visit)
    partner_event("bookings@v1",visit_at+1,visit) # repeat is not a second capture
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
        funnel = metrics.json()["mature_funnel_loss"]
        rows = {r["stage_id"]:r for r in funnel["stages"]}
        assert funnel["scope"]["business_id"]==scope["business_id"] and not funnel["causality_proven"] and not funnel["outreach_authorized"]
        assert [(rows[k]["previous_stage_count"], rows[k]["current_stage_count"]) for k in
                ("lead_to_qualification","qualification_to_order","order_to_payment")] == [(30,4),(4,2),(2,2)]
        assert funnel["primary_review_stage"] == "lead_to_qualification"
        assert rows["qualification_to_order"]["review_lead_ids"] == sorted([old[1].lead_id,recent[1].lead_id])
        assert "invoice:"+old_order.invoice_id in rows["order_to_payment"]["evidence_refs"]
        assert all(rows[k]["observed_loss_rate"] is None for k in ("impression_to_click","click_to_bot_start","bot_start_to_lead"))
        assert (rows["payment_to_repeat"]["previous_stage_count"],rows["payment_to_repeat"]["current_stage_count"],rows["payment_to_repeat"]["unknown_count"],rows["payment_to_repeat"]["observed_loss_rate"]) == (2,0,0,1.0)
        foreign_funnel=client.get(base+"/funnel-metrics",headers=foreign).json()["mature_funnel_loss"]
        assert all(row["previous_stage_count"] in {None,0} and not row["evidence_refs"] for row in foreign_funnel["stages"])
        if os.environ.get("STAGE_REPEAT_CAPTURE_PROOF") == "1":
            repeat = purchase(old[0],"repeat-verified",55)
            before = list(provider_calls)
            result = client.get(base+"/funnel-metrics",headers=headers)
            assert result.status_code==200
            row = result.json()["mature_funnel_loss"]["stages"][6]
            assert (row["previous_stage_count"],row["current_stage_count"],row["unknown_count"],row["observed_loss_rate"])==(2,1,0,.5)
            assert row["review_lead_ids"]==[recent[0].lead_id]
            assert "invoice:"+repeat.invoice_id in row["evidence_refs"] and "invoice:"+old_order.invoice_id in row["evidence_refs"]
            assert before==provider_calls
            purchase(recent[0],"repeat-unverified",20,False)
            before=list(provider_calls)
            row=client.get(base+"/funnel-metrics",headers=headers).json()["mature_funnel_loss"]["stages"][6]
            assert (row["previous_stage_count"],row["current_stage_count"],row["unknown_count"],row["observed_loss_rate"])==(2,1,1,None)
            assert before==provider_calls
            foreign_row=client.get(base+"/funnel-metrics",headers=foreign).json()["mature_funnel_loss"]["stages"][6]
            assert foreign_row["previous_stage_count"]==0 and foreign_row["evidence_refs"]==[]
            if os.getenv("BAI_REPEAT_BROWSER_ROOT"):
                _repeat_browser(surface.http_app,{"owner":{"key":headers["x-api-key"],**scope},"foreign":{"key":foreign["x-api-key"],"tenant_id":scope["tenant_id"],"business_id":"foreign"}})
                assert before==provider_calls
            print("REPEAT_CAPTURE_OWNER_JOURNEY_VERIFIED")
            return
        if os.environ.get("STAGE1105_LATE_QUALIFICATION_PROOF") == "1":
            [proposal] = metrics.json()["buyer_qualification"]["experiment_proposals"]
            payload = {**proposal["payload"],"draft_only":True}
            # The order existed inside its 30-day observation horizon, but the
            # authoritative PSP receipt only became known today. No backfill label.
            with patch("time.time",return_value=(now-25*day)/1000):
                lead=recent[1]
                late_order=ctx["purchase"].prepare_purchase(**scope,lead_id=lead.lead_id,customer_id=lead.customer_id,
                    program_id=ctx["published"]["id"],offer_id="verified",idempotency_key="late-capture")
                opened=checkout.open_checkout(**scope,order_id=late_order.order_id)
            proofs[opened.external_reference]=ProviderSettlementEvidence(provider_name="sandbox",merchant_id="merchant",external_reference=opened.external_reference,
                order_id=late_order.order_id,invoice_id=late_order.invoice_id,**scope,currency=late_order.currency,amount_minor=late_order.amount_minor,status="succeeded",evidence_id="late-capture")
            assert settlement.reconcile(**scope,order_id=late_order.order_id).provider_verified
            status=client.get(base+"/orders/"+late_order.order_id,headers=headers).json()
            assert status["strict_capture_verified"] and status["payment_proof_known_at_ms"] > lead.created_at_ms+30*day
            before=list(provider_calls)
            blocked=client.get(base+"/funnel-metrics",headers=headers).json()["buyer_qualification"]
            assert not blocked["experiment_proposals"] and blocked["channels"][0]["unverified_money_leads"]==1
            assert blocked["channels"][0]["historical_capture_rate"] is None
            auth={**headers,"x-action-id":"qualification-stale-after-late-proof","x-idempotency-key":"qualification-stale-after-late-proof"}
            assert client.post("/actions/execute",json={"action_type":"create_experiment@v1","payload":payload},headers=auth).status_code==409
            assert client.get(base+"/qualification-experiments",headers=headers).json()["experiments"]==[]
            assert not list(store.iter_events(tenant_id="tenant-a",event_type="experiment.state_changed@v1"))
            assert not list(store.iter_events(tenant_id="tenant-a",event_type="experiment.assignment_recorded@v1"))
            assert provider_calls==before
            print("LATE_QUALIFICATION_PROOF_BLOCKED")
            return
        if os.environ.get("STAGE35_MATURE_ADVISORY_PROOF") == "1":
            advice=metrics.json()["mature_qualification_advisory"]
            assert advice["saved_hypothesis_ids"]==[] and advice["actor_id"]==actor
            assert advice["hypothesis"]["action_hints"]["lead_count"]==30
            assert advice["hypothesis"]["action_hints"]["qualified_count"]==4
            assert client.get(base+"/funnel-metrics",headers=foreign).json()["mature_qualification_advisory"] is None
            key=advice["action_id"]
            auth={**headers,"x-action-id":key,"x-idempotency-key":key}
            body={"action_type":"growth_strategy_generate@v1","payload":{**scope,"user_id":actor,"channel":"web","goal":advice["goal"]}}
            before=list(provider_calls)
            result=client.post("/actions/execute",json=body,headers=auth)
            assert result.status_code==200 and result.json()["status"]=="verified",result.text
            [hid]=client.get(base+"/funnel-metrics",headers=headers).json()["mature_qualification_advisory"]["saved_hypothesis_ids"]
            assert hid and client.post("/actions/execute",json=body,headers=auth).json()==result.json()
            assert provider_calls==before
            if os.environ.get("STAGE36_GROWTH_WORK_PROOF") == "1":
                import json
                from datetime import datetime, timedelta
                from zoneinfo import ZoneInfo

                from application.organization.registry import business_timezone
                fp=advice["goal"]["mature_qualification_fingerprint"]
                valid_ids=advice["hypothesis"]["action_hints"]["review_lead_ids"]
                selected=next(lead for lead in old[2:]+recent[2:] if lead.lead_id in valid_ids and lead.lead_id!=old[2].lead_id)
                current=ctx["leads"].get(**scope,lead_id=selected.lead_id)
                tz=business_timezone(store,**scope)
                local=(datetime.now(ZoneInfo(tz))+timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
                args={"lead_id":selected.lead_id,"expected_updated_at_ms":current.updated_at_ms,"local_start":local,"timezone":tz,"next_contact_action":"clarify_need","growth_review":fp}
                def crm(op,arg,action,auth_headers=headers):
                    return client.post("/actions/execute",json={"action_type":"sales_pipeline@v1","payload":{**scope,"user_id":actor,"channel":"web","op":op,"arg":json.dumps(arg)}},headers={**auth_headers,"x-action-id":action,"x-idempotency-key":action})
                assert crm("crm_next",args,"foreign-growth",foreign).status_code==403
                bad=crm("crm_next",{**args,"growth_review":"a"*64},"bad-growth")
                assert bad.status_code!=200 or bad.json()["status"]!="verified",bad.text
                assert client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"]==[]
                action=crm("crm_next",args,"growth-work")
                assert action.status_code==200 and action.json()["status"]=="verified",action.text
                from application.decisioning.authenticated_command import verify_crm_next
                from runtime.wiring import load_archived_decision
                details=action.json()["details"]
                archived=load_archived_decision(tenant_id=scope["tenant_id"],decision_id=details["decision_id"]).decision
                assert verify_crm_next(store,scope["tenant_id"],scope["business_id"],actor,archived.payload,details)
                assert not verify_crm_next(store,scope["tenant_id"],scope["business_id"],actor,archived.payload,{**details,"decision_id":"api-command:tenant-a:other"})
                assert crm("crm_next",args,"growth-work").json()==action.json()
                progress=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]
                [work]=progress["rows"]
                assert progress["review_completion"]=={"growth_review":fp,"completed_lead_ids":[selected.lead_id],"blocked_lead_ids":[]}
                assert work["hypothesis_id"]==hid and work["lead_id"]==selected.lead_id and work["qualification_fact_id"] is None and work["captured_orders"]==work["unconfirmed_capture_orders"]==0
                assert client.get(base+"/funnel-metrics",headers=foreign).json()["mature_growth_work"]["rows"]==[]
                rev=action.json()["details"]["lead"]["updated_at_ms"]
                duplicate=crm("crm_next",{**args,"expected_updated_at_ms":rev},"growth-work-repeat")
                assert duplicate.status_code!=200 or duplicate.json()["status"]!="verified",duplicate.text
                assert len(client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"])==1
                assert provider_calls==before
                qualified=crm("crm_stage",{"lead_id":selected.lead_id,"expected_updated_at_ms":rev,"stage":"qualified"},"growth-qualification")
                assert qualified.status_code==200 and qualified.json()["status"]=="verified",qualified.text
                after=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]
                assert after["rows"][0]["qualification_fact_id"] and after["rows"][0]["qualification_at_ms"]>work["work_at_ms"]
                real_order=purchase(selected,"growth-work-paid",None)
                assert provider_calls==before+["checkout","lookup"]
                [paid]=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"]
                assert (paid["captured_orders"],paid["currently_eligible_orders"],paid["unconfirmed_capture_orders"])==(1,1,0)
                # Genuine synthetic settlement through InvoiceRegistry, but the canonical fact was
                # recorded after the observation horizon despite its earlier PSP observation.
                original_record=ctx["invoices"].record_payment
                def late_record(**kw):
                    return original_record(**{**kw,"event_metadata":{**kw["event_metadata"],"recorded_at_ms":work["window_end_ms"]+1}})
                with patch.object(ctx["invoices"],"record_payment",side_effect=late_record):
                    late_order=purchase(selected,"growth-work-late-known",None)
                late_status=client.get(base+"/orders/"+late_order.order_id,headers=headers).json()
                assert late_status["strict_capture_verified"] and late_status["payment_proof_observed_at_ms"]<=work["window_end_ms"]<late_status["payment_proof_known_at_ms"]
                manual_order=purchase(selected,"growth-work-manual",None,False)
                read_only_calls=list(provider_calls)
                [partial]=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"]
                assert (partial["captured_orders"],partial["currently_eligible_orders"],partial["unconfirmed_capture_orders"])==(1,1,2)
                assert partial["unconfirmed_capture_order_ids"]==sorted([late_order.order_id,manual_order.order_id])
                reversed_ids.add(real_order.order_id)
                [reversed_row]=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"]
                assert (reversed_row["captured_orders"],reversed_row["currently_eligible_orders"],reversed_row["unconfirmed_capture_orders"])==(1,0,2)
                assert provider_calls==read_only_calls
                ctx["leads"].record_work(**scope,lead_id=old[2].lead_id,actor_id=actor,idempotency_key="new-mature-q",status="qualified",occurred_at_ms=now-70*day)
                latest=client.get(base+"/funnel-metrics",headers=headers).json()
                assert latest["mature_qualification_advisory"]["action_id"]!=key and latest["mature_growth_work"]["rows"]==[reversed_row]
                assert latest["mature_growth_work"]["causality_proven"] is False and latest["mature_growth_work"]["outreach_sent"] is False
                # Advance only the report's observation clock, not the signed commands or actual provider.
                with patch("time.time_ns",return_value=(work["window_end_ms"]+2*day)*1_000_000):
                    closed=client.get(base+"/funnel-metrics",headers=headers).json()["mature_growth_work"]["rows"]
                    assert closed==[reversed_row], "late-known historical evidence must not reopen a closed measurement window"
                    if os.getenv("BAI_REPEAT_BROWSER_ROOT"):
                        _repeat_browser(surface.http_app,{"owner":{"key":headers["x-api-key"],**scope},"foreign":{"key":foreign["x-api-key"],"tenant_id":scope["tenant_id"],"business_id":"foreign"}},script="growth-work-capture-owner-proof.mjs",marker="GROWTH_WORK_CAPTURE_SIGNED_BROWSER_OK")
                assert provider_calls==read_only_calls
                store.append_event({"tenant_id":"tenant-a","event_type":"admin_role_set","user_id":"admin","payload":{"target_user_id":actor,"role":"owner","business_id":"business-a","enabled":False}})
                assert client.get(base+"/funnel-metrics",headers=headers).status_code==403
                assert crm("crm_next",args,"growth-work-revoked").status_code==403
                print("MATURE_GROWTH_WORK_VERIFIED")
                return
            ctx["leads"].record_work(**scope,lead_id=old[2].lead_id,actor_id=actor,idempotency_key="new-mature-q",status="qualified",occurred_at_ms=now-70*day)
            current=client.get(base+"/funnel-metrics",headers=headers).json()["mature_qualification_advisory"]
            assert current["action_id"]!=key and current["saved_hypothesis_ids"]==[]
            assert client.post("/actions/execute",json=body,headers=auth).status_code==409
            assert provider_calls==before
            print("MATURE_GROWTH_ADVISORY_VERIFIED")
            return
        referral = metrics.json()["verified_partner_referral_captures"]
        assert referral["rows"] == [{"partner_id":partner["partner_id"],"channel":"telegram","captured_orders":1,
            "current_eligible_orders":1,"verified_gross_minor_by_currency":{"RUB":old_order.amount_minor},
            "current_eligible_minor_by_currency":{"RUB":old_order.amount_minor}}]
        assert referral["unallocated_by_reason"] == {"no_verified_referral":1}
        assert referral["strict_order_count"] == 2 and referral["gross_only"] and not referral["external_conversion_sent"]
        assert referral["profit_minor"] is None
        assert client.get(base+"/funnel-metrics",headers=foreign).json()["verified_partner_referral_captures"]["strict_order_count"] == 0
        second = parse_partner("Other referral | services | 12 | opted_in |")
        partner_event("partners@v1",visit_at-1,second)
        partner_event("bookings@v1",visit_at+2,{**visit,"partner_id":second["partner_id"]})
        ambiguous = client.get(base+"/funnel-metrics",headers=headers).json()["verified_partner_referral_captures"]
        assert ambiguous["rows"] == [] and ambiguous["unallocated_by_reason"] == {"ambiguous_partner":1,"no_verified_referral":1}
        partner_event("bookings@v1",visit_at+3,{**visit,"crm_lead_id":None})
        invalid = client.get(base+"/funnel-metrics",headers=headers).json()["verified_partner_referral_captures"]
        assert invalid["rows"] == [] and invalid["unallocated_by_reason"] == {"unbound_or_conflicting_referral":1,"no_verified_referral":1}
        due_lead = old[0]
        ctx["leads"].record_work(**scope, lead_id=due_lead.lead_id, actor_id=actor, idempotency_key="stage7-due",
            next_contact_at_ms=1, status="qualified")
        due = client.get(base+"/funnel-metrics", headers=headers).json()
        assert due["overdue_lead_review"] == [{"lead_id":due_lead.lead_id, "stage":"qualified", "channel":"telegram",
            "due_at_ms":1, "next_contact_action":None, "origin_status":"verified_first_party", "product_refs_from_orders":[{"kind":"program","id":ctx["published"]["id"]}],
            "review_only":True, "outreach_authorized":False}]
        assert client.get(base+"/funnel-metrics",headers=foreign).json()["overdue_lead_review"] == []
        assert client.get(base+"/leads/"+due_lead.lead_id+"/context",headers=headers).status_code==200
        assert client.get(base+"/leads/"+due_lead.lead_id+"/context",headers=foreign).status_code==404
        import json
        command={"action_type":"sales_pipeline@v1","payload":{**scope,"user_id":actor,"channel":"web","op":"crm_next",
            "arg":json.dumps({"lead_id":due_lead.lead_id,"expected_updated_at_ms":ctx["leads"].get(**scope,lead_id=due_lead.lead_id).updated_at_ms,"next_contact_at_ms":now+day})}}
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
        provider_before=list(provider_calls)
        partial = {r["stage_id"]:r for r in client.get(base+"/funnel-metrics",headers=headers).json()["mature_funnel_loss"]["stages"]}
        assert (partial["order_to_payment"]["previous_stage_count"],partial["order_to_payment"]["current_stage_count"],
                partial["order_to_payment"]["unknown_count"],partial["order_to_payment"]["observed_loss_rate"]) == (3,2,1,None)
        assert provider_calls==provider_before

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
        ctx["leads"].record_work(**scope, lead_id=recent[2].lead_id, actor_id=actor, idempotency_key="late-q",
            status="qualified", occurred_at_ms=now-19*day)
        late=client.get(base+"/funnel-metrics",headers=headers).json()["mature_funnel_loss"]
        late_rows={r["stage_id"]:r for r in late["stages"]}
        assert late["diagnostic_counts"]["order_without_prior_qualification"] == 1
        assert late_rows["qualification_to_order"]["current_stage_count"] == 3
        assert late_rows["order_to_payment"]["current_stage_count"] == 2  # historic verified capture, not current eligibility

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



def _repeat_browser(app, config, script="repeat-capture-owner-proof.mjs", marker="REPEAT_CAPTURE_SIGNED_BROWSER_OK"):
    """Optional real TLS loopback/browser proof against the exact signed boot app."""
    import socket
    import threading

    import uvicorn
    from fastapi.responses import FileResponse, HTMLResponse

    root=Path(os.environ["BAI_REPEAT_BROWSER_ROOT"]).resolve()
    assert root.name.startswith("businessaios-repeat-capture-proof-") and root.is_dir()
    assert (root/"bundle.js").is_file() and (root/"cert.pem").is_file() and (root/"key.pem").is_file()
    @app.get("/__fixture__/scope")
    def fixture_scope(): return config
    @app.get("/__fixture__/repeat")
    def fixture_page(): return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/styles.css"><div id="root"></div><script type="module" src="/bundle.js"></script>')
    @app.get("/bundle.js")
    def fixture_bundle(): return FileResponse(root/"bundle.js",media_type="application/javascript")
    @app.get("/styles.css")
    def fixture_styles(): return FileResponse(root/"styles.css",media_type="text/css")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,log_level="warning",lifespan="off",ssl_certfile=str(root/"cert.pem"),ssl_keyfile=str(root/"key.pem")))
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        deadline=time.monotonic()+15
        while not server.started and time.monotonic()<deadline and thread.is_alive():
            time.sleep(.1)
        assert server.started
        result=subprocess.run(["node",str(Path(__file__).resolve().parents[1]/"browser"/script)],env={**os.environ,"NODE_EXTRA_CA_CERTS":str(root/"cert.pem"),"PROOF_UI":f"https://127.0.0.1:{port}"},capture_output=True,text=True,timeout=60)
        assert result.returncode==0,result.stdout+result.stderr
        assert result.stdout.count(marker)==2
        print(result.stdout)
    finally:
        server.should_exit=True
        thread.join(timeout=10)


if __name__=="__main__":
    _run()
