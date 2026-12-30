"""One business catalog/CRM/order/invoice path for any product or service, no payments."""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from adapters.api.fastapi.provider_webhook_routes import register_provider_webhook_routes
from application.business_autonomy.provider_admin_service import ProviderAdminService
from application.business_autonomy.provider_catalog import provider_map
from application.commerce.phase18_commercial_access import CanonicalPaidProgramAccess, customer_order_page
from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
from application.commerce.phase18_commercial_order import (
    OFFERING_ORDER_KIND,
    CommercialProgramPurchaseService,
    read_commercial_order,
)
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from application.organization.registry import OrganizationRegistry
from billing.invoice_registry import InvoiceRegistry
from billing.phase18_commercial_settlement import CommercialSettlementReconciler
from contracts.order import Order, OrderLifecycleStatus
from core.policies.telegram.router import handle
from crm.customer_registry import CustomerRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_business_admin
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.platform.client_outcome_postgres_registry import PostgresJsonRegistryBackend
from runtime.platform.client_outcome_sqlite_core import SQLiteJsonRegistryBackend, _SQLiteOwner
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from security.secret_contract import SecretRef
from security.secret_vault import InMemorySecretVault
from tests.unit.telegram_p1a._support import make_ctx, validate_proposal_binding


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_signed_owner_offering_quote_order_invoice_and_customer_readback(tmp_path, monkeypatch, backend):
    dsn = os.getenv("BAI_TEST_STAGE39_POSTGRES_DSN") if backend == "postgres" else None
    if backend == "postgres":
        if not dsn: pytest.skip("isolated stage39 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert parsed.hostname == "127.0.0.1" and parsed.username == "bai_stage39" and parsed.path == "/bai_stage39_proof"

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("BAI_WEBHOOK_RECIPIENT_BINDING_STRICT", "1")
    monkeypatch.setenv("BAI_COMMERCIAL_RECONCILIATION_ENABLED", "1")
    tenant, account, secret = "tenant-" + uuid4().hex, "10001", "fixture-secret"
    claims = SQLiteIdempotencyStore(tmp_path / "claims.db")
    def order_backend():
        return (PostgresJsonRegistryBackend(namespace="order", dsn=dsn) if dsn else
                SQLiteJsonRegistryBackend(namespace="order", owner=_SQLiteOwner(tmp_path / "orders.db")))
    vault = InMemorySecretVault()
    provider = provider_map()["telegram_bot"]
    owner_policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="offering-test-pepper"))
    owners = {business: {"X-API-Key": owner_policy.issue_owner_session(tenant_id=tenant, business_id=business, subject=actor)[1]}
              for business, actor in (("a", "100"), ("b", "200"))}
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=owner_policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    for business in owners:
        for field, value in (("webhook_secret", secret), ("bot_token", account+":fixture-token")):
            vault.seed_plaintext(ref=SecretRef(tenant_id=tenant, connector_id=provider.connector_id, scope=business,
                secret_name=f"{provider.connector_id}.{field}"), plaintext=value)
    path = str(tmp_path / "events.db")
    def store_factory():
        return PostgresEventStore(dsn, enabled=True) if dsn else SqliteEventStore(path)
    received = []

    class Processor:
        def process(self, *, handoff):
            received.append(handoff["inbound_message"]["metadata"])
            return {"accepted": True, "decision_envelope": {"decision_id": f"fixture-{len(received)}"}}

    class NoPayment:
        def create_checkout(self, *_a, **_kw):
            pytest.fail("generic offering payment is not configured")

        def fetch_settlement_evidence(self, **_kw):
            pytest.fail("generic offering settlement must not reach a provider")

        def reversal_reader(self, **_kw):
            pytest.fail("generic offering must not infer current payment eligibility")

    def app_for(store):
        customers = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        conversations = ConversationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
        messages = MessageRegistry(event_store=store, idempotency_store=claims)
        leads = LeadRegistry(event_store=store, idempotency_store=claims)
        programs = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=customers)
        orders = OrderStore(backend=order_backend(), event_store=store, require_event_spine=True)
        invoices = InvoiceRegistry(event_store=store, idempotency_store=claims)
        purchases = CommercialProgramPurchaseService(leads=leads, customers=customers, programs=programs, offers=None,
            orders=orders, invoices=invoices, event_store=store)
        no_payment = NoPayment()
        checkout = CommercialCheckoutCoordinator(purchase_service=purchases, payment_adapter=no_payment, event_store=store, idempotency_store=claims)
        settlement = CommercialSettlementReconciler(purchases=purchases, checkouts=checkout, payment_verifier=no_payment, configured_merchant_id="fixture")
        paid_access = CanonicalPaidProgramAccess(purchases=purchases, checkouts=checkout, reversal_reader=no_payment.reversal_reader)
        context = CommercialJourneyContextReader(leads=leads, customers=customers, conversations=conversations,
            messages=messages, programs=programs, orders=orders, invoices=invoices, checkouts=checkout, paid_access=paid_access)
        ingress = ProviderAdminService(onboarding_service=None, secret_vault=vault, connector_secret_scope=None,
            activation_store=SimpleNamespace(get=lambda **kw: SimpleNamespace(connected=True, onboarding_ready=True)), idempotency_store=claims,
            inbound_processor=Processor(), customer_registry=customers, conversation_registry=conversations,
            message_registry=messages, lead_registry=leads, customer_event_store=store)
        handlers = ProviderAdminRouteHandlers(service_factory=lambda **_: ingress, customer_event_store=store, customer_registry=customers)
        app, router = FastAPI(), APIRouter()
        register_provider_webhook_routes(router=router, provider_admin_handlers=handlers)
        register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=purchases, checkout=checkout,
            settlement=settlement, context_reader=context, event_store=store, paid_access=paid_access)
        app.include_router(router)
        return app, purchases, checkout, paid_access

    def grant(store, business, actor, enabled=True):
        store.append_event({"tenant_id": tenant, "user_id": "admin", "event_type": "admin_role_set", "payload": {
            "tenant_id": tenant, "business_id": business, "target_user_id": actor, "role": "owner", "enabled": enabled}})

    def native(store, raw, *, business, actor):
        cmd, _, arg = raw.partition(" ")
        ctx = make_ctx(user_id=actor, tenant=tenant, roles=["owner"], product={"product_id":"organization_platform"},
                       settings={"sales:business":{"business_id":business}}, cmd=cmd, args=arg, text=raw)
        action, payload = validate_proposal_binding(handle(ctx, default_price_rub=990), ctx)
        assert action == "business_admin@v1" and payload["business_id"] == business
        decision = SimpleNamespace(action=action, decision_id=uuid4().hex, correlation_id=uuid4().hex, payload=payload)
        def write(**kw):
            store.append_event({"tenant_id":tenant, "event_type":kw["event_type"], "user_id":kw["user_id"], "payload":kw["payload"]})
            return {"ok":True}
        def send(**kw):
            if kw.get("track_event_type"):
                write(event_type=kw["track_event_type"], user_id=kw["user_id"], payload=kw["track_payload"])
            return {"ok":True,"router_evidence":{"source":"telegram","message_id":"fixture"}}
        return handle_business_admin({**payload,"tenant_id":tenant,"channel":"telegram"}, SimpleNamespace(send_message=send, track_event=write), SimpleNamespace(decision=decision), event_store=store)

    base = "/business-workspace/commercial"
    with store_factory() as store:
        for business, actor, price in (("a","100","1500"), ("b","200","8000")):
            OrganizationRegistry(event_store=store, idempotency_store=claims).create(tenant_id=tenant, business_id=business, organization_id=business, name=business, idempotency_key=business)
            grant(store,business,actor)
            assert native(store, "/offering_add individual | Предложение A | Условия", business=business, actor=actor)["ok"]
            assert native(store, f"/price Предложение A | {price} RUB", business=business, actor=actor)["ok"]
        # Conflicting name and price created before the current catalog entity are never inferred as a payable quote.
        for command in ("/offering_add individual | Неоднозначное", "/offering_add group | Неоднозначное", "/price Неоднозначное | 900 RUB", "/price Предварительная цена | 300 RUB", "/offering_add individual | Предварительная цена"):
            assert native(store,command,business="a",actor="100")["ok"]
        app, purchases, checkout, paid_access = app_for(store)
        with TestClient(app, base_url="https://testserver") as client:
            def post(business, seq, actor, *, invalid=False):
                raw = {"update_id":seq,"message":{"message_id":seq,"from":{"id":actor},"chat":{"id":actor,"type":"private"},"text":"fixture inquiry"}}
                return client.post(f"/providers/webhook/{tenant}/{business}/telegram_bot", content=json.dumps(raw).encode(), headers={"X-Telegram-Bot-Api-Secret-Token":"wrong" if invalid else secret})
            assert post("a",1,42,invalid=True).status_code==403
            assert post("a",1,42).status_code==200
            assert post("b",1,42).status_code==200
            assert post("a",2,43).status_code==200
            first, foreign, other = received
            assert first["customer_id"] not in {foreign["customer_id"], other["customer_id"]}
            def quote(business):
                r = client.get(base+"/services", headers=owners[business])
                assert r.status_code==200, r.text
                assert r.json()["business_id"]==business
                rows = r.json()["offerings"]
                return next(x["quote"] for x in rows if x["title"]=="Предложение A"), rows
            qa, rows = quote("a")
            qb,_ = quote("b")
            assert qa["amount_minor"]==150000 and qb["amount_minor"]==800000 and qa["fingerprint"]!=qb["fingerprint"]
            assert all(x["quote"] is None and x["quote_unavailable_reason"]=="commercial_offering_price_title_ambiguous" for x in rows if x["title"]=="Неоднозначное")
            assert next(x for x in rows if x["title"]=="Предварительная цена")["quote"] is None
            body = {"lead_id":first["lead_id"],"customer_id":first["customer_id"],"offering_id":qa["offering_id"],"offer_fingerprint":qa["fingerprint"],"idempotency_key":"new-offering-order"}
            assert client.post(base+"/orders",json=body).status_code==401
            assert client.post(base+"/orders",json={**body,"program_id":"fake-program"},headers=owners["a"]).status_code==422
            assert client.post(base+"/orders",json={**body,"amount_minor":1},headers=owners["a"]).status_code==422
            assert client.post(base+"/orders",json=body,headers=owners["b"]).status_code==404
            assert client.post(base+"/orders",json={**body,"customer_id":other["customer_id"]},headers=owners["a"]).status_code==409
            assert client.post(base+"/orders",json={**body,"offer_fingerprint":qb["fingerprint"]},headers=owners["a"]).status_code==409
            # The offer's direction is authoritative, not just its title and price.
            assert native(store,"/direction_add Направление 1",business="a",actor="100")["ok"]
            assert native(store, f"/offering_direction {qa['offering_id']} | 1",business="a",actor="100")["ok"]
            rebound,_ = quote("a")
            assert rebound["fingerprint"] != qa["fingerprint"], "scope change invalidates an old quote even with the same price"
            assert client.post(base+"/orders",json=body,headers=owners["a"]).status_code==409
            body["offer_fingerprint"]=rebound["fingerprint"]
            assert native(store,"/direction_archive 1",business="a",actor="100")["ok"]
            archived, rows = quote("a")
            assert archived is None and next(x for x in rows if x["title"]=="Предложение A")["quote_unavailable_reason"]=="commercial_scope_offering_unavailable"
            assert client.post(base+"/orders",json=body,headers=owners["a"]).status_code==409
            assert native(store,"/direction_restore 1",business="a",actor="100")["ok"]
            restored,_ = quote("a")
            assert restored["amount_minor"]==qa["amount_minor"] and restored["fingerprint"] not in {qa["fingerprint"], rebound["fingerprint"]}
            assert client.post(base+"/orders",json=body,headers=owners["a"]).status_code==409
            body["offer_fingerprint"]=restored["fingerprint"]
            # Price ABA is not a new approval of a previously rendered quote.
            assert native(store,"/price Предложение A | 1600 RUB",business="a",actor="100")["ok"]
            assert native(store,"/price Предложение A | 1500 RUB",business="a",actor="100")["ok"]
            assert quote("a")[0]["fingerprint"] != restored["fingerprint"]
            assert client.post(base+"/orders",json=body,headers=owners["a"]).status_code==409
            assert native(store,"/price Предложение A | 1700 RUB",business="a",actor="100")["ok"]
            assert client.post(base+"/orders",json=body,headers=owners["a"]).status_code==409
            assert not purchases.orders.list_for_business(tenant_id=tenant,business_id="a")
            assert not purchases.invoices.list_for_business(tenant_id=tenant,business_id="a")
            qa,_ = quote("a")
            body["offer_fingerprint"]=qa["fingerprint"]
            created = client.post(base+"/orders",json=body,headers=owners["a"])
            assert created.status_code==200, created.text
            order = created.json()
            assert order["program_id"] is None and order["offering_id"]==qa["offering_id"]
            assert order["invoice_status"]=="issued" and order["paid_minor"]==0 and order["amount_minor"]==170000
            assert native(store,"/price Предложение A | 2000 RUB",business="a",actor="100")["ok"]
            assert client.post(base+"/orders",json=body,headers=owners["a"]).json()==order
            assert len(purchases.invoices.list_for_business(tenant_id=tenant,business_id="a"))==1
            detail_url=base+"/orders/"+order["order_id"]
            detail=client.get(detail_url,headers=owners["a"]).json()
            assert detail["offering_title"]=="Предложение A" and detail["amount_minor"]==170000
            assert not detail["provider_verified"] and not detail["current_payment_eligible"] and not detail["checkout_supported"] and not detail["fulfilment_supported"]
            assert client.post(detail_url+"/checkout",json={},headers=owners["a"]).status_code==409
            assert client.post(detail_url+"/reconcile",json={},headers=owners["a"]).status_code==409
            assert client.get(detail_url,headers=owners["b"]).status_code==404
            assert client.get(base+"/orders",headers=owners["b"]).json()["orders"]==[]
            context=client.get(base+"/leads/"+first["lead_id"]+"/context", headers=owners["a"]).json()
            assert context["orders"][0]["offering_id"]==qa["offering_id"] and not context["orders"][0]["delivery_verified"]
            for row in (first,other):
                purchases.leads.record_work(tenant_id=tenant,business_id="a",lead_id=row["lead_id"],actor_id="100",
                    idempotency_key="overdue-"+row["lead_id"],next_contact_at_ms=1,status="qualified")
            review=client.get(base+"/funnel-metrics",headers=owners["a"])
            assert review.status_code==200, review.text
            due={item["lead_id"]:item for item in review.json()["overdue_lead_review"]}
            assert due[first["lead_id"]]["product_refs_from_orders"]==[{"kind":"offering","id":qa["offering_id"]}]
            assert due[other["lead_id"]]["product_refs_from_orders"]==[]
            assert all(item["review_only"] and not item["outreach_authorized"] for item in due.values())
            assert client.get(base+"/funnel-metrics",headers=owners["b"]).json()["overdue_lead_review"]==[]
            with pytest.raises(ValueError,match="offering_fulfilment_authority_unconfigured"):
                purchases.orders.transition_order(tenant_id=tenant,business_id="a",order_id=order["order_id"],lifecycle_status=OrderLifecycleStatus.FULFILLED,occurred_at_ms=4_000_000_000_000)
            assert purchases.orders.get_canonical_order(order["order_id"],tenant_id=tenant,business_id="a").order_kind==OFFERING_ORDER_KIND
            grant(store,"a","100",False)
            for private_url in (base+"/orders", detail_url, detail_url+"/attribution", base+"/reconciliation", base+"/funnel-metrics", base+"/services", base+"/leads/"+first["lead_id"]+"/context", base+"/leads/"+first["lead_id"]+"/funnel-advisory"):
                assert client.get(private_url, headers=owners["a"]).status_code==403, private_url
            assert client.post(detail_url+"/checkout",json={},headers=owners["a"]).status_code==403
            assert client.post(detail_url+"/reconcile",json={},headers=owners["a"]).status_code==403
            assert client.get(base+"/orders",headers=owners["b"]).json()["orders"]==[]
            assert client.post(base+"/orders",json={**body,"idempotency_key":"role-revoked"},headers=owners["a"]).status_code==403
            grant(store,"a","100",True)
    with store_factory() as reopened:
        app, purchases, checkout, paid_access=app_for(reopened)
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get(detail_url,headers=owners["a"]).json()==detail
            assert client.post(base+"/orders",json=body,headers=owners["a"]).json()==order
        rows,_=customer_order_page(purchases,checkout,paid_access,tenant_id=tenant,business_id="a",customer_id=first["customer_id"],page=0,size=10)
        assert rows==[{"title":"Предложение A","amount_minor":170000,"currency":"RUB","invoice_status":"issued","order_status":"active","verified":False,"eligible":False,"checkout_supported":False}]
        assert customer_order_page(purchases,checkout,paid_access,tenant_id=tenant,business_id="a",customer_id=other["customer_id"],page=0,size=10)[0]==[]
        assert not purchases.programs.list_for_business(tenant_id=tenant,business_id="a",limit=50)

        # Two actual interrupted purchase states: committed Order without Invoice,
        # and a committed draft Invoice whose issue was interrupted. New request
        # and restart must not need the vanished browser idempotency key.
        with TestClient(app,base_url="https://testserver") as client:
            interrupted = {}
            def fail(**_):
                raise RuntimeError("fixture_invoice_operation_interrupted")
            for title, op, price in (("Комплект материалов", "create", "2800"), ("Выездная услуга", "issue", "3200")):
                assert native(reopened, f"/offering_add individual | {title} | Условия", business="a",actor="100")["ok"]
                assert native(reopened, f"/price {title} | {price} RUB", business="a",actor="100")["ok"]
                quote = next(row["quote"] for row in client.get(base+"/services",headers=owners["a"]).json()["offerings"] if row["title"]==title)
                payload = {"lead_id":other["lead_id"],"customer_id":other["customer_id"],"offering_id":quote["offering_id"],
                           "offer_fingerprint":quote["fingerprint"],"idempotency_key":"interrupted-"+op}
                with monkeypatch.context() as m:
                    m.setattr(purchases.invoices,op,fail)
                    with pytest.raises(RuntimeError,match="fixture_invoice_operation_interrupted"):
                        client.post(base+"/orders",json=payload,headers=owners["a"])
                saved = next(row for row in client.get(base+"/orders",headers=owners["a"]).json()["orders"] if row["offering_id"]==quote["offering_id"])
                status = "not_created" if op=="create" else "draft"
                assert saved["invoice_status"]==status and saved["payment_readiness_reason"]=="invoice_recovery_required"
                assert saved["amount_minor"]==int(price)*100 and saved["paid_minor"]==0 and not saved["provider_verified"] and not saved["current_payment_eligible"]
                assert not saved["checkout_supported"] and not saved["fulfilment_supported"]
                assert client.get(base+"/orders/"+saved["order_id"],headers=owners["a"]).json()==saved
                assert client.post(base+"/orders/"+saved["order_id"]+"/checkout",json={},headers=owners["a"]).status_code==409
                assert client.post(base+"/orders/"+saved["order_id"]+"/reconcile",json={},headers=owners["a"]).status_code==409
                interrupted[op]=saved
                assert native(reopened, f"/price {title} | 9999 RUB",business="a",actor="100")["ok"]
            context=client.get(base+"/leads/"+other["lead_id"]+"/context",headers=owners["a"]).json()
            assert {row["billing_status"] for row in context["orders"]}=={"not_created","draft"}
            assert all(not row["delivery_verified"] and not row["external_payment_verified"] for row in context["orders"])
            report=client.get(base+"/funnel-metrics",headers=owners["a"]).json()
            assert report["externally_verified_order_count"]==0
            assert set(report["order_review_by_blocker"]["invoice_recovery_required"]["order_ids"])=={row["order_id"] for row in interrupted.values()}
            rec=client.get(base+"/reconciliation",headers=owners["a"]).json()
            assert not rec["clean"] and set(rec["incomplete_order_ids"])=={row["order_id"] for row in interrupted.values()}
            customer_rows,_=customer_order_page(purchases,checkout,paid_access,tenant_id=tenant,business_id="a",customer_id=other["customer_id"],page=0,size=10)
            assert {row["invoice_status"] for row in customer_rows}=={"not_created","draft"}
            assert all(not row["verified"] and not row["eligible"] for row in customer_rows)

    def recover(op):
        with store_factory() as independent:
            independent_app,*_=app_for(independent)
            with TestClient(independent_app,base_url="https://testserver") as client:
                result=client.post(base+"/orders/"+interrupted[op]["order_id"]+"/recover-invoice",json={},headers=owners["a"])
                assert result.status_code==200,result.text
                return result.json()

    with store_factory() as reopened:
        app, purchases, checkout, paid_access=app_for(reopened)
        with TestClient(app,base_url="https://testserver") as client:
            url=base+"/orders/"+interrupted["create"]["order_id"]+"/recover-invoice"
            assert client.post(url,json={},headers=owners["b"]).status_code==404
            assert client.post(url,json={"amount_minor":1},headers=owners["a"]).status_code==422
            grant(reopened,"a","100",False)
            assert client.post(url,json={},headers=owners["a"]).status_code==403
            grant(reopened,"a","100",True)
            assert client.get(base+"/orders/"+interrupted["create"]["order_id"],headers=owners["a"]).json()["invoice_status"]=="not_created"

    for op, original in interrupted.items():
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_replay, second_replay = list(pool.map(recover,[op,op]))
        assert first_replay==second_replay
        assert first_replay["invoice_status"]=="issued" and first_replay["paid_minor"]==0
        assert all(first_replay[field]==original[field] for field in ("order_id","invoice_id","amount_minor","currency","offering_id","lead_id","customer_id"))
        assert not first_replay["provider_verified"] and not first_replay["current_payment_eligible"]
        assert not first_replay["checkout_supported"] and not first_replay["fulfilment_supported"]

    with store_factory() as reopened:
        app,purchases,checkout,paid_access=app_for(reopened)
        assert len(purchases.orders.list_for_business(tenant_id=tenant,business_id="a"))==3
        assert len(purchases.invoices.list_for_business(tenant_id=tenant,business_id="a"))==3
        for saved in interrupted.values():
            coords=dict(tenant_id=tenant,business_id="a",order_id=saved["order_id"])
            owned, link=read_commercial_order(purchases.orders,**coords)
            for changed in ({**link,"amount_minor":1},{**link,"invoice_id":"other-invoice"},{**link,"direction_id":"different"},{**link,"quote_revision":"f"*64}):
                corrupt=SimpleNamespace(get_canonical_order=lambda *a,**kw:owned,get_order_specialization=lambda **kw:changed)
                with pytest.raises(RuntimeError,match="commercial_offering_original_quote_invalid"):
                    read_commercial_order(corrupt,**coords)
            facts=purchases.invoices._projector._facts(tenant_id=tenant,business_id="a",invoice_id=saved["invoice_id"])
            assert [row["fact_type"] for row in facts]==["invoice.created","invoice.issued"]
        with TestClient(app,base_url="https://testserver") as client:
            rec=client.get(base+"/reconciliation",headers=owners["a"]).json()
            assert rec["clean"] and rec["incomplete_order_ids"]==[]
            assert client.get(base+"/funnel-metrics",headers=owners["a"]).json()["externally_verified_order_count"]==0
            # A committed v1 invoice/order is historical evidence, not a new
            # quote. Preserve its immutable amount and idempotent retry.
            legacy_id, legacy_invoice = purchases._ids(tenant,"a","legacy-offering-order")
            original_order, old_link = read_commercial_order(purchases.orders,tenant_id=tenant,business_id="a",order_id=order["order_id"])
            legacy_link = {k:v for k,v in old_link.items() if k not in {"quote_revision","direction_id"}}
            legacy_link.update(format="commercial_offering_v1", invoice_id=legacy_invoice)
            old_quote = {**{k:legacy_link[k] for k in ("offering_id","offer_id","catalog_id","amount_minor","currency")},
                         "title":legacy_link["offering_title"],"tenant_id":tenant,"business_id":"a"}
            legacy_link["offer_fingerprint"] = hashlib.sha256(json.dumps(old_quote,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
            legacy_order = purchases.orders.create_order(Order(order_id=legacy_id,tenant_id=tenant,business_id="a",order_kind=OFFERING_ORDER_KIND,
                state_key="awaiting_payment",created_at_ms=original_order.created_at_ms,updated_at_ms=original_order.updated_at_ms),specialization=legacy_link)
            purchases._ensure_invoice(legacy_order,legacy_link)
            legacy_body = {**body,"idempotency_key":"legacy-offering-order","offer_fingerprint":legacy_link["offer_fingerprint"]}
            assert client.post(base+"/orders",json=legacy_body,headers=owners["a"]).json()["order_id"]==legacy_id
            assert client.get(base+"/orders/"+legacy_id,headers=owners["a"]).json()["amount_minor"]==170000
            assert client.post(base+"/orders",json={**legacy_body,"idempotency_key":"uncommitted-old-quote"},headers=owners["a"]).status_code==409

            purchases.leads.archive(tenant_id=tenant,business_id="a",lead_id=other["lead_id"],idempotency_key="stale-recovery-lead")
            assert client.post(base+"/orders/"+interrupted["create"]["order_id"]+"/recover-invoice",json={},headers=owners["a"]).status_code==409
            assert len(purchases.invoices.list_for_business(tenant_id=tenant,business_id="a"))==4
