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
