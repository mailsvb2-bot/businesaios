"""Existing signed commercial route, durable first-party facts, no providers."""
from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from application.organization.registry import OrganizationRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore


def prepare(tmp_path, store):
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="fixture"))
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
                                security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    headers = {}
    for tenant, business, user in (("t", "a", "owner-a"), ("t", "b", "owner-b"), ("foreign", "a", "owner-foreign")):
        OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id=tenant, business_id=business, organization_id=business, name=business, idempotency_key=user)
        append(store, tenant, business, 1, "admin_role_set", {"target_user_id": user, "role": "owner", "enabled": True})
        headers[user] = {"X-API-Key": policy.issue_owner_session(tenant_id=tenant, business_id=business, subject=user)[1]}
    return auth, headers


def append(store, tenant, business, at, event_type, payload):
    store.append_event({"tenant_id": tenant, "user_id": "fixture", "event_type": event_type,
                        "timestamp_ms": at, "payload": {**payload, "tenant_id": tenant, "business_id": business}})


def seed(store):
    tenant, business = "t", "a"
    def event(at, step, **kw):
        append(store, tenant, business, at, "bookings@v1", {"step": step, **kw})
    def money(at, step, **kw):
        append(store, tenant, business, at, "business_admin@v1", {"step": step, **kw})
    scope = {"tenant_id": tenant, "business_id": business, "scope_type": "OFFERING",
             "offering_id": "one", "direction_id": "direction"}
    event(10, "slot_opened", slot_id="slot", offering_id="one", direction_id="direction")
    event(11, "promotion_saved", slot_id="slot", promotion_id="campaign", offering_id="one", direction_id="direction",
          source_token="source-private-token", channel="telegram", scope_type="OFFERING", commercial_scope=scope)
    for customer, step in (("first", "booked"), ("cross", "booked"), ("lost", "promotion_opened"), ("unpaid", "booked")):
        event(12, step, promotion_id="campaign", slot_id="slot", source_token="source-private-token", customer_id=customer,
              commercial_scope=scope, scope_type="OFFERING")
    for payment, customer, offering, amount in (("p1", "first", "one", 10000), ("p2", "cross", "two", 20000), ("p3", "first", None, 30000)):
        money(13, "payment_recorded", payment_id=payment, customer_id=customer, offering_id=offering,
              direction_id="direction", currency="RUB", amount_minor=amount)
    money(14, "payment_refunded", payment_id="p1", refund_id="refund-1", amount_minor=2000)
    money(15, "payment_refunded", payment_id="p1", refund_id="refund-1", amount_minor=2000)
    for t, b in (("t", "b"), ("foreign", "a")):
        append(store, t, b, 13, "business_admin@v1", {"step": "payment_recorded", "payment_id": "p1",
               "customer_id": "first", "offering_id": "one", "direction_id": "direction", "currency": "USD", "amount_minor": 8000})


def app_for(store, auth):
    app, router = FastAPI(), APIRouter()
    # Actual analytics owner is SQLite. No actual provider or program orders in this fixture.
    from application.lead.registry import LeadRegistry
    from lead_outcomes.client_outcome_order_store import OrderStore
    purchases = SimpleNamespace(leads=LeadRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()),
                                orders=OrderStore(event_store=store))
    register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=purchases, event_store=store)
    app.include_router(router)
    return app


def test_signed_reopen_scoped_refund_cross_sell_and_losses(tmp_path):
    path = str(tmp_path / "db.sqlite")
    with SqliteEventStore(path) as store:
        auth, headers = prepare(tmp_path, store)
        seed(store)
    with SqliteEventStore(path) as store:
        with TestClient(app_for(store, auth), base_url="https://testserver") as client:
            url = "/business-workspace/commercial/funnel-metrics"
            report = client.get(url, headers=headers["owner-a"])
            assert report.status_code == 200, report.text
            result = report.json()["first_party_attribution"]
            assert result["owner_recorded_only"] and not result["external_conversion_sent"]
            assert result["profit_minor"] is None and result["roas"] is None
            rows = {r["status"]: r for r in result["money"]}
            assert rows["attributed"]["net_recorded_minor"] == 8000
            assert rows["cross_sell"]["advertised_offering_id"] == "one"
            assert rows["cross_sell"]["offering_id"] == "two"
            assert rows["unattributed"]["net_recorded_minor"] == 30000
            assert result["funnels"] == [dict(promotion_id="campaign", opened=4, booked=3, paid=1,
                                                opened_not_booked=1, booked_without_recorded_payment=2)]
            assert "source-private-token" not in report.text and '"customer_id"' not in report.text
            for actor in ("owner-b", "owner-foreign"):
                foreign = client.get(url, headers=headers[actor]).json()["first_party_attribution"]
                assert all(row["currency"] == "USD" and row["status"] == "unattributed" for row in foreign["money"])
                assert not foreign["funnels"]
            assert client.get(url).status_code == 401
            append(store, "t", "a", 16, "admin_role_set", {"target_user_id": "owner-a", "role": "owner", "enabled": False})
            assert client.get(url, headers=headers["owner-a"]).status_code == 403


def test_signed_advertising_receipts_and_unallocated_promotion_candidates(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    from application.business_flows import ad_spend_guard, promotions
    from contracts.ad_signal import DIRECT_COST_VERIFICATION_CONTRACT
    from contracts.product_contract import CommercialScope

    path=str(tmp_path/"reconciliation.sqlite")
    base="https://fixture.invalid"
    monkeypatch.setenv("PUBLIC_BASE_URL",base)
    observed=datetime.now(UTC)
    day=observed.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()
    canonical=promotions.public_url(base,"source-private-token")
    def publication(store, draft, account, campaign, url, *, at=2, verified_at=5):
        def fact(ts,step,**kw):
            append(store,"t","a",ts,"business_admin@v1",{"step":step,"draft_id":draft,**kw})
        fact(at,"ad_drafted",title="Service",text="Repair service",url=url)
        fact(at+1,"ad_target_selected",account_id=account,campaign_id=str(campaign),ad_group_id="9")
        fact(at+2,"ad_publish_authorized",provider="yandex_direct",gateway="bootstrap.ads_write_gateway.submit_reviewed_ad_publication",
             publication={"status":"pending","provider_object_id":"109"})
        fact(verified_at,"ad_publication_checked",publication={"status":"verified","provider_object_id":"109"})
    def save(store,tenant,business,account,campaign,client,amount,currency,now):
        scope=CommercialScope(tenant,business,"BUSINESS")
        revision=ad_spend_guard.budget_view(store,tenant,business)["revision"]
        report=dict(status="verified",provider="yandex_direct",timezone="Europe/Moscow",account_id=account,campaign_id=campaign,
            client_id=client,report_date=day,tenant_id=tenant,business_id=business,cost_micros=amount,currency=currency,observed_at=now.isoformat(),verification_contract=DIRECT_COST_VERIFICATION_CONTRACT)
        return ad_spend_guard.record_provider_cost(store,scope,revision=revision,report=report,account_id=account,campaign_id=campaign,report_date=day,now=now)
    with SqliteEventStore(path) as store:
        auth,headers=prepare(tmp_path,store)
        seed(store)
        publication(store,"d1","acc",7,canonical)
        publication(store,"wrong-host","other",7,promotions.public_url("https://other.invalid","source-private-token"))
        publication(store,"future","future",8,canonical,at=int((observed+timedelta(days=2)).timestamp()*1000),verified_at=int((observed+timedelta(days=2,seconds=1)).timestamp()*1000))
        publication(store,"retargeted","retargeted",9,canonical)
        append(store,"t","a",7,"business_admin@v1",{"step":"ad_target_selected","draft_id":"retargeted","account_id":"retargeted","campaign_id":"10","ad_group_id":"9"})
        publication(store,"valid-other","retargeted",9,canonical)
        save(store,"t","a","acc",7,10,123456789,"RUB",observed)
        save(store,"t","a","acc",7,10,1000001,"RUB",observed+timedelta(seconds=1))
        save(store,"t","a","other",7,11,500000,"USD",observed)
        save(store,"t","a","future",8,12,1000000,"RUB",observed)
        save(store,"t","a","retargeted",9,13,3000000,"RUB",observed)
        save(store,"t","a","retargeted",10,13,4000000,"RUB",observed)
        save(store,"t","b","acc",7,10,123,"USD",observed)
        save(store,"foreign","a","acc",7,10,321,"EUR",observed)
        # Simulate one old durable pre-version observation, without retrospective marking.
        from application.business_flows.automation_policy import budget_state
        save(store,"t","a","legacy",12,15,7000000,"RUB",observed)
        key,raw,state=budget_state(store,"t","a")
        for receipt in state["provider_costs"].values():
            if receipt["account_id"]=="legacy":
                del receipt["verification_contract"]
        assert store.compare_and_set_setting(tenant_id="t",key=key,expected=raw,value=state)
    with SqliteEventStore(path) as store, TestClient(app_for(store,auth),base_url="https://testserver") as client:
        url="/business-workspace/commercial/funnel-metrics"
        response=client.get(url,headers=headers["owner-a"])
        assert response.status_code==200,response.text
        result=response.json()["advertising_reconciliation"]
        assert result["observed_cost_micros_by_currency"]=={"RUB":"9000001","USD":"500000"} and result["observed_receipt_count"]==6
        assert result["legacy_cost_micros_by_currency"]=={"RUB":"7000000"}
        assert not result["cost_allocated"] and not result["cost_coverage_complete"] and result["roas"] is None and result["profit_minor"] is None
        rows={(r["account_id"],r["campaign_id"]):r for r in result["rows"]}
        bound=rows[("acc","7")]
        assert bound["source_provenance"]=="strict_transport_v1" and rows[("legacy","12")]["source_provenance"]=="legacy_observation"
        assert not rows[("legacy","12")]["promotion_candidates"]
        assert bound["binding_status"]=="unique_observed_publication_candidate",bound
        assert bound["cost_micros"]=="1000001" and bound["promotion_candidates"][0]["commercial_scope"]["offering_id"]=="one"
        assert bound["promotion_candidates"][0]["promotion_id"]=="campaign"
        assert rows[("other","7")]["binding_status"]==rows[("future","8")]["binding_status"]==rows[("retargeted","10")]["binding_status"]=="unmapped"
        assert rows[("retargeted","9")]["binding_status"]=="ambiguous_or_partial"
        assert "source-private-token" not in response.text and "customer_id" not in response.text
        for actor,totals in (("owner-b",{"USD":"123"}),("owner-foreign",{"EUR":"321"})):
            foreign=client.get(url,headers=headers[actor]).json()["advertising_reconciliation"]
            assert foreign["observed_cost_micros_by_currency"]==totals and not foreign["rows"][0]["promotion_candidates"]
        # Corrupt mapping does not erase verified cost or imply no expenses.
        append(store,"t","a",8,"business_admin@v1",{"step":"ad_drafted","draft_id":"broken"})
        unavailable=client.get(url,headers=headers["owner-a"]).json()["advertising_reconciliation"]
        assert unavailable["observed_cost_micros_by_currency"]==result["observed_cost_micros_by_currency"]
        assert all(r["binding_status"]==("legacy_provenance_unverified" if r["source_provenance"]=="legacy_observation" else "mapping_unavailable") for r in unavailable["rows"])
        append(store,"t","a",20,"admin_role_set",{"target_user_id":"owner-a","role":"owner","enabled":False})
        assert client.get(url,headers=headers["owner-a"]).status_code==403
