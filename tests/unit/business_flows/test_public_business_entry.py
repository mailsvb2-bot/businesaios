"""Public pages: the form reaches the CRM and the sales pipeline only through the decision path; reads expose nothing private."""
from __future__ import annotations

import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.public_pages_routes import register_public_pages_routes
from application.business_flows import promotions as pm
from application.business_flows import public_business_entry as entry
from application.business_flows.projection import flow_payloads
from application.organization.registry import OrganizationRegistry
from contracts.customer import CustomerIdentityConflict
from core.policies.telegram.routes.business_flow_routes import handle_business_flow_routes
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
from runtime.integration import public_web_ingress as web
from security.secret_vault import InMemorySecretVault

BID = str(uuid.UUID(int=7))
URL = f"{entry.PATH}/{entry.business_token(BID)}"
FORM = {"name": " Анна ", "email": "A@X.ru", "phone": "+7 (900) 111-22-33", "consent": "yes", "source": "vk", "campaign_ref": "c1"}


@pytest.fixture
def site(flow, monkeypatch):
    monkeypatch.setattr(flow.store, "append_event", flow.store.events.append, raising=False)
    OrganizationRegistry(event_store=flow.store, idempotency_store=InMemoryIdempotencyStore()).create(
        tenant_id="t1", business_id=BID, organization_id=BID, idempotency_key="o", name="Студия <b>", occurred_at_ms=1)
    crm = CustomerRegistry(event_store=flow.store, idempotency_store=InMemoryIdempotencyStore(), pii_vault=InMemorySecretVault())

    def ensure(*, decision_id, correlation_id, customer_id=None, **kw):
        try:
            if customer_id:
                crm.attach_identity(customer_id=customer_id, **kw)
                return {"ok": True, "customer_id": customer_id}
            return {"ok": True, "customer_id": crm.ensure_customer_identity(**kw).customer.customer_id}
        except CustomerIdentityConflict:
            return {"ok": False, "reason": "identity_conflict"}

    flow.effects.ensure_customer_identity = ensure
    decided = []

    def gateway(*, issuer, executor, state):
        proposal = handle_business_flow_routes(SimpleNamespace(state=state, callback_data="", callback_query_id="", args="", cmd="", is_admin=False), user_id=state.user_id)
        decided.append(proposal)
        handle_sales_pipeline({"tenant_id": state.tenant_id, **proposal.payload}, flow.effects,
                              SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c")), event_store=flow.store, now_ms=int(time.time() * 1000))

    monkeypatch.setattr(web, "execute_runtime_decision", gateway)
    router = APIRouter()
    register_public_pages_routes(router=router, ingress=web.PublicWebIngress(core=None, executor=None, event_store=flow.store, tenant_id="t1", owner_user_id="owner1"))
    app = FastAPI()
    app.include_router(router)
    leads = lambda: [p for p in flow_payloads(flow.store, tenant_id="t1", event_type="sales_pipeline@v1", business_id=BID) if p["step"] == "lead_inbound"]  # noqa: E731
    return SimpleNamespace(http=TestClient(app, follow_redirects=False), flow=flow, crm=crm, decided=decided, leads=leads)


def test_form_creates_one_customer_and_one_lead_without_messages_or_contacts_in_the_lead(site):
    shown = site.http.get(URL + "?source=v%27%3E%3Cx")
    assert shown.status_code == 200 and "Студия &lt;b&gt;" in shown.text and "v&#x27;&gt;&lt;x" in shown.text
    assert "frame-ancestors 'none'" in shown.headers["content-security-policy"] and shown.headers["cache-control"].startswith("no-store")
    assert "Спасибо" in site.http.post(URL, data=FORM).text and "Спасибо" in site.http.post(URL, data=FORM).text
    lead, = site.leads()
    assert (lead["source"], lead["origin"], lead["campaign_ref"], lead["consent_version"]) == ("website", "vk", "c1", entry.CONSENT_VERSION)
    assert "x.ru" not in repr(lead) and "9001112233" not in repr(lead) and len(site.decided) == 1 and site.flow.effects.sent == []
    record = site.crm.get_customer(tenant_id="t1", business_id=BID, customer_id=lead["customer_id"])
    assert {(i.channel, i.external_subject) for i in record.identities} == {("email", "a@x.ru"), ("phone", "79001112233")}


@pytest.mark.parametrize(("change", "status"), [({"consent": ""}, 400), ({"name": ""}, 400), ({"email": "", "phone": ""}, 400), ({"email": "@x"}, 400),
                                                ({"name": "я" * 201}, 400), ({"name": "я" * 9000}, 413), ({"company": "bot"}, 200)])
def test_bad_or_automated_forms_never_reach_a_decision(site, change, status):
    assert site.http.post(URL, data={**FORM, **change}).status_code == status
    assert site.decided == [] and site.leads() == []


def test_contacts_of_two_customers_are_not_merged_and_a_flood_is_stopped(site, monkeypatch):
    for channel, subject in (("email", "a@x.ru"), ("phone", "79001112233")):
        site.crm.ensure_customer_identity(tenant_id="t1", business_id=BID, channel=channel, external_subject=subject)
    assert site.http.post(URL, data=FORM).status_code == 409 and site.leads() == []
    monkeypatch.setattr(entry, "DAILY_LEAD_LIMIT", 0)
    assert site.http.post(URL, data={**FORM, "email": "new@x.ru", "phone": ""}).status_code == 409 and site.leads() == []


def test_unknown_business_promotion_and_event_open_nothing(site):
    assert site.http.get(entry.PATH + "/unknown").status_code == 404 and site.http.post(entry.PATH + "/unknown", data=FORM).status_code == 404
    assert site.http.get(pm.PUBLIC_PATH + "?source=cpg_000000000000").status_code == 410
    assert site.http.get("/e/" + "s" * 32).status_code == 404 and site.decided == []


def test_promotion_page_offers_only_connected_messengers(site, monkeypatch):
    brief = pm.Brief("Студия", "Йога", "Йога", "", "01.01.2027 10:00", 60)
    fact = pm.save({}, slot_id="s1", channel="telegram", brief=brief, new_token="Tok_1234567890ab")
    site.flow.store.events.append({"tenant_id": "t1", "user_id": "u", "event_type": "bookings@v1", "timestamp_ms": 1, "payload": {**fact, "tenant_id": "t1"}})
    url = f"{pm.PUBLIC_PATH}?source={pm.start_payload('Tok_1234567890ab')}"
    assert site.http.get(url).status_code == 503
    link = SimpleNamespace(platform="telegram", url="https://t.me/studio_bot?start=x")
    monkeypatch.setattr("runtime.handler_impl.domains.business_catalog_ops._destination", lambda *a, **k: SimpleNamespace(messengers=(link,)))
    page = site.http.get(url)
    assert page.status_code == 200 and "https://t.me/studio_bot?start=x" in page.text and "Telegram" in page.text


def test_event_link_leads_to_the_published_site_page(site, monkeypatch):
    slug = "s" * 32
    for fact in ({"step": "pub_event_created", "event_id": "e1", "title": "Вебинар", "kind": "webinar", "starts_at": "2099-01-01T09:00:00+00:00",
                  "timezone": "Europe/Moscow", "slug": slug, "provider_key": "zoom"}, {"step": "pub_event_status", "event_id": "e1", "status": "published"}):
        site.flow.store.events.append({"tenant_id": "t1", "user_id": "u", "event_type": "event_series@v1", "timestamp_ms": 1,
                                       "payload": {**fact, "tenant_id": "t1", "business_id": BID}})
    assert "/event_register " + slug in site.http.get("/e/" + slug).text
    monkeypatch.setenv("BAI_PUBLIC_SITE_URL", "https://site.example.ru/")
    monkeypatch.setattr("application.public_site.event_landing_registry.EventLandingRegistry.get", lambda self, **kw: SimpleNamespace(is_published=True))
    moved = site.http.get(f"/e/{slug}?source=ads&x=1")
    assert moved.status_code == 302 and moved.headers["location"] == f"https://site.example.ru/?event_tenant=t1&event_business={BID}&event_id=e1&source=ads"


def test_page_address_is_https_and_works_for_any_business_id():
    assert len(entry.business_token(BID)) == 22 and entry.resolve_entry(entry.business_token("shop-1"), ["shop-1", BID]) == "shop-1"
    with pytest.raises(ValueError, match="HTTPS"):
        entry.entry_url(public_base_url="http://x", business_id=BID)
