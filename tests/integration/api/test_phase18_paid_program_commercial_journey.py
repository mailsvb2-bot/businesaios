"""Sale -> real canonical PSP evidence -> paid enrollment -> revocation, no fake success."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from application.commerce.phase18_commercial_access import CanonicalPaidProgramAccess
from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from billing.invoice_registry import InvoiceRegistry
from billing.payment_provider_contract import PaymentCheckoutSession
from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
from core.offers.offer_types import OfferSummary
from crm.customer_registry import CustomerRegistry
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault


class CanonicalOrderBackendFixture:
    """Same durable-backend contract survives recreation of OrderStore."""
    def __init__(self):
        self.rows = {}

    def replace(self, key, value):
        self.rows[key] = value

    def register_unique(self, key, value):
        if key in self.rows:
            raise ValueError("duplicate")
        self.rows[key] = value

    def get(self, key):
        return self.rows[key]

    def maybe_get(self, key):
        return self.rows.get(key)

    def items(self):
        return tuple(self.rows.items())


class Catalog:
    def resolve(self, *, key):
        return SimpleNamespace(
            id="canonical-offer-catalog",
            list_offers=lambda: [OfferSummary(
                offer_id="course", title="Paid training",
                base_price_rub=1200, meta={
                    "program_id": key.product_id, "business_id": key.business_id,
                },
            )],
        )


class SandboxCheckout:
    def __init__(self):
        self.calls = 0

    def create_checkout(self, request):
        self.calls += 1
        return PaymentCheckoutSession(
            tenant_id=request.tenant_id, provider_name="sandbox",
            external_reference="merchant-payment-1",
            checkout_url="https://sandbox.example/checkout/payment-1",
            status="pending", amount_minor=request.amount_minor, currency=request.currency,
        )


class ServerSettlementVerifier:
    def __init__(self, evidence):
        self.evidence = evidence
        self.calls = 0

    def fetch_settlement_evidence(self, **scope):
        self.calls += 1
        assert scope["provider_name"] == "sandbox"
        assert scope["external_reference"] == "merchant-payment-1"
        return self.evidence


def environment(web=None, data_dir=None, stack=None, *, events=None, idem=None):
    scope = dict(tenant_id="tenant-a", business_id="business-a")
    if data_dir is None:
        events = MemoryEventStore() if events is None else events
        idem = InMemoryIdempotencyStore() if idem is None else idem
    else:
        from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
        from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
        events, idem = stack.enter_context(SqliteEventStore(str(data_dir / "events.sqlite"))), SQLiteIdempotencyStore(data_dir / "claims.sqlite")
        stack.callback(idem.sqlite_backend.close)
    customers = CustomerRegistry(
        event_store=events, idempotency_store=idem, pii_vault=InMemorySecretVault(),
    )
    customer = customers.ensure_customer_identity(
        **scope, channel="telegram", external_subject="paid-buyer-1",
    ).customer
    programs = ProgramPublicationRegistry(
        event_store=events, idempotency_store=idem, customer_registry=customers,
    )
    program = programs.publish(
        **scope, actor_id="owner-a", title="Paid training",
        lessons=[{"title": "Introduction", "content_kind": "text", "content_ref": "Lesson text"}],
        access_mode="paid", idempotency_key="paid-training-a",
    )
    leads = LeadRegistry(event_store=events, idempotency_store=idem)
    leads.create(
        **scope, lead_id="lead-one", idempotency_key="lead-one",
        customer_id=customer.customer_id, conversation_id="conversation-one",
        channel="telegram",
    )
    order_backend = CanonicalOrderBackendFixture()
    orders = OrderStore(event_store=events, backend=order_backend)
    invoices = InvoiceRegistry(event_store=events, idempotency_store=idem)
    purchases = CommercialProgramPurchaseService(
        leads=leads, customers=customers, programs=programs,
        offers=Catalog(), orders=orders, invoices=invoices,
    )
    lead_id = "lead-one"
    if web:
        lead_id = web(events, idem, purchases)
        customer = customers.get_customer(**scope, customer_id=leads.get(**scope, lead_id=lead_id).customer_id).customer
    order = purchases.prepare_purchase(
        **scope, lead_id=lead_id, customer_id=customer.customer_id,
        program_id=program["id"], offer_id="course", idempotency_key="buyer-one",
    )
    psp = SandboxCheckout()
    checkout = CommercialCheckoutCoordinator(
        purchase_service=purchases, payment_adapter=psp,
        event_store=events, idempotency_store=idem,
    )
    session = checkout.open_checkout(**scope, order_id=order.order_id)
    evidence = ProviderSettlementEvidence(
        provider_name="sandbox", merchant_id="merchant-one",
        external_reference=session.external_reference, order_id=order.order_id,
        invoice_id=order.invoice_id, **scope, currency=order.currency,
        amount_minor=order.amount_minor, status="succeeded", evidence_id="psp-proof-one",
    )
    verifier = ServerSettlementVerifier(evidence)
    settlement = CommercialSettlementReconciler(
        purchases=purchases, checkouts=checkout, payment_verifier=verifier,
        configured_merchant_id="merchant-one",
    )
    reversal = {"reversed": False, "available": True}

    def reversal_reader(**_):
        if not reversal["available"]:
            raise RuntimeError("commercial_reversal_authority_unavailable")
        return reversal["reversed"]

    paid_access = CanonicalPaidProgramAccess(
        purchases=purchases, checkouts=checkout, reversal_reader=reversal_reader,
    )
    programs.bind_paid_access_authority(paid_access)
    return SimpleNamespace(**locals())


def test_customer_order_page_uses_reversal_authority_and_only_own_orders():
    from application.commerce.phase18_commercial_access import customer_order_page
    env = environment()
    def view(customer_id=env.customer.customer_id):
        return customer_order_page(env.purchases, env.checkout, env.paid_access, **env.scope,
                                   customer_id=customer_id, page=0, size=2)[0]
    assert view("different-customer") == []
    before, = view()
    assert before["invoice_status"] == "issued" and not before["verified"] and not before["eligible"]
    env.settlement.reconcile(**env.scope, order_id=env.order.order_id)
    paid, = view()
    assert paid["invoice_status"] == "paid" and paid["verified"] and paid["eligible"]
    env.reversal["reversed"] = True
    reversed_order, = view()
    assert reversed_order["verified"] and not reversed_order["eligible"]
    assert not any(key in paid for key in ("order_id", "invoice_id", "checkout_url", "lessons"))
    assert env.psp.calls == 1


def test_whole_sale_paid_program_access_durable_replay_and_live_revocation():
    e = environment()
    scope, p, order, cid = e.scope, e.program, e.order, e.customer.customer_id
    assert e.psp.calls == 1
    assert e.paid_access.require_access(**scope, program_id=p["id"], customer_id=cid) is False
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        e.programs.enroll_customer(
            **scope, actor_id="owner-a", program_id=p["id"], customer_id=cid,
        )
    assert e.programs.list_enrollments(**scope, program_id=p["id"]) == []
    settled = e.settlement.reconcile(**scope, order_id=order.order_id)
    assert settled.provider_verified is True
    assert settled.billing_status == "paid"
    assert e.settlement.reconcile(**scope, order_id=order.order_id) == settled
    assert e.paid_access.require_access(**scope, program_id=p["id"], customer_id=cid) is True
    enrollment = e.programs.enroll_customer(
        **scope, actor_id="owner-a", program_id=p["id"], customer_id=cid,
    )
    assert enrollment["status"] == "awaiting_delivery"
    assert e.programs.enroll_customer(
        **scope, actor_id="owner-a", program_id=p["id"], customer_id=cid,
    ) == enrollment
    draft = e.programs.lesson_send_plan(
        **scope, program_id=p["id"], enrollment_id=enrollment["id"],
        lesson_position=1, channel="telegram",
    )
    assert draft["execution_allowed"] is False
    assert len([x for x in e.events if (x.get("payload") or {}).get("fact_type") ==
                "invoice.payment_recorded"]) == 1

    # Re-create read owners from the same canonical event spine, not a local grant.
    restored_invoices = InvoiceRegistry(event_store=e.events, idempotency_store=e.idem)
    restored_orders = OrderStore(event_store=e.events, backend=e.order_backend)
    restored_purchases = CommercialProgramPurchaseService(
        leads=e.leads, customers=e.customers, programs=e.programs,
        offers=Catalog(), orders=restored_orders, invoices=restored_invoices,
    )
    restored_checkout = CommercialCheckoutCoordinator(
        purchase_service=restored_purchases, payment_adapter=e.psp,
        event_store=e.events, idempotency_store=e.idem,
    )
    restored_access = CanonicalPaidProgramAccess(
        purchases=restored_purchases, checkouts=restored_checkout,
        reversal_reader=e.reversal_reader,
    )
    assert restored_access.require_access(**scope, program_id=p["id"], customer_id=cid)

    e.reversal["reversed"] = True
    assert not e.paid_access.require_access(**scope, program_id=p["id"], customer_id=cid)
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        e.programs.lesson_send_plan(
            **scope, program_id=p["id"], enrollment_id=enrollment["id"],
            lesson_position=1, channel="telegram",
        )
    e.reversal["reversed"] = False
    e.reversal["available"] = False
    # Active paid access still fails closed if current reversal proof is unavailable.
    with pytest.raises(RuntimeError, match="commercial_reversal_authority_unavailable"):
        e.paid_access.require_access(**scope, program_id=p["id"], customer_id=cid)
    e.invoices.credit(
        **scope, invoice_id=order.invoice_id, idempotency_key="credit-revoked",
    )
    # A known closed invoice denies access even offline; no external lookup is needed.
    assert not restored_access.require_access(**scope, program_id=p["id"], customer_id=cid)
    assert not e.paid_access.require_access(**scope, program_id=p["id"], customer_id=cid)


def test_manual_paid_and_mixed_partial_money_do_not_launder_as_verified_psp():
    e = environment()
    scope, order = e.scope, e.order
    e.invoices.record_payment(
        **scope, invoice_id=order.invoice_id, idempotency_key="manual-money",
        amount_minor=order.amount_minor,
    )
    assert e.paid_access.require_access(
        **scope, program_id=e.program["id"], customer_id=e.customer.customer_id,
    ) is False
    with pytest.raises(RuntimeError, match="commercial_settlement_paid_without_matching_proof"):
        e.settlement.reconcile(**scope, order_id=order.order_id)

    f = environment()
    f.invoices.record_payment(
        **f.scope, invoice_id=f.order.invoice_id,
        idempotency_key="partially-paid-manual", amount_minor=100,
    )
    with pytest.raises(RuntimeError, match="commercial_settlement_mixed_invoice_payments_not_supported"):
        f.settlement.reconcile(**f.scope, order_id=f.order.order_id)
    assert not f.paid_access.require_access(
        **f.scope, program_id=f.program["id"], customer_id=f.customer.customer_id,
    )


def test_wrong_psp_proof_cross_business_and_missing_reversal_are_fail_closed():
    e = environment()
    assert e.paid_access.require_access(
        tenant_id="tenant-a", business_id="business-b",
        program_id=e.program["id"], customer_id=e.customer.customer_id,
    ) is False
    e.verifier.evidence = replace(e.verifier.evidence, merchant_id="wrong-merchant")
    with pytest.raises(RuntimeError, match="commercial_settlement_provider_provenance_invalid"):
        e.settlement.reconcile(**e.scope, order_id=e.order.order_id)
    assert not e.paid_access.require_access(
        **e.scope, program_id=e.program["id"], customer_id=e.customer.customer_id,
    )
    with pytest.raises(TypeError, match="commercial_reversal_authority_required"):
        CanonicalPaidProgramAccess(
            purchases=e.purchases, checkouts=e.checkout, reversal_reader=None,
        )


def test_authenticated_settlement_route_denies_forged_money_and_reads_canonical_status(tmp_path):
    e = environment()
    app, owner, alien = commercial_app(tmp_path, e)
    base = "/business-workspace/commercial/orders/" + e.order.order_id
    program_base = "/business-workspace/programs/" + e.program["id"]
    with TestClient(app, base_url="https://testserver") as client:
        headers = {"X-API-Key": owner}
        payload = {"customer_id": e.customer.customer_id}
        denied = client.post(program_base + "/enrollments", headers=headers, json=payload)
        assert denied.status_code == 409
        assert denied.json()["detail"] == "program_paid_entitlement_not_verified"
        assert client.post(base + "/reconcile").status_code == 401
        assert client.post(base + "/reconcile", headers={"X-API-Key": alien}).status_code == 404
        assert client.post(base + "/reconcile", headers=headers, json={
            "status": "succeeded", "amount_minor": e.order.amount_minor,
        }).status_code == 422
        before = client.get(base, headers=headers)
        assert before.status_code == 200
        assert before.json()["provider_verified"] is False
        receipt = client.post(base + "/reconcile", headers=headers, json={})
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["provider_verified"] is True
        allowed = client.post(program_base + "/enrollments", headers=headers, json=payload)
        assert allowed.status_code == 200, allowed.text
        enrolled = allowed.json()
        assert enrolled["customer_id"] == e.customer.customer_id
        assert enrolled["status"] == "awaiting_delivery"
        assert len(client.get(program_base + "/enrollments", headers=headers).json()["enrollments"]) == 1
        plan = client.get(
            program_base + "/enrollments/" + enrolled["id"] + "/lessons/1/send-plan",
            params={"channel": "telegram"}, headers=headers,
        )
        assert plan.status_code == 200 and plan.json()["execution_allowed"] is False
        after = client.get(base, headers=headers)
        assert after.json()["provider_verified"] is True
        assert after.json()["paid_minor"] == e.order.amount_minor
        assert client.post(base + "/reconcile", headers=headers, json={}).json() == receipt.json()
        assert client.get(base, headers={"X-API-Key": alien}).status_code == 404
        assert client.post(program_base + "/enrollments", headers={"X-API-Key": alien},
                           json=payload).status_code == 404
        e.invoices.credit(**e.scope, invoice_id=e.order.invoice_id, idempotency_key="credit-after-http")
        denied_plan = client.get(
            program_base + "/enrollments/" + enrolled["id"] + "/lessons/1/send-plan",
            params={"channel": "telegram"}, headers=headers,
        )
        assert denied_plan.status_code == 409
        assert denied_plan.json()["detail"] == "program_paid_entitlement_not_verified"


@pytest.mark.parametrize("durable", [False, True])
def test_private_webinar_registration_checkout_and_revocable_lessons(monkeypatch, tmp_path, durable, request):
    from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
    from application.public_site.event_landing_registry import EventLandingRegistry
    from runtime.messaging.conversation_registry import ConversationRegistry
    from runtime.messaging.message_registry import MessageRegistry
    from tests.integration.api.test_phase18_webinar_participant_journey import (
        create_webinar,
        owner_access,
        owner_commands,
    )
    from tests.unit.application.public_site.test_event_landing_registry_phase18 import _content

    monkeypatch.setenv("BAI_EVENT_REGISTRATION_LINKS_ENABLED", "1")
    monkeypatch.setenv("API_CONTROL_PLANE_API_KEY_PEPPER", "webinar-test-private-pepper")
    scope = dict(tenant_id="tenant-a", business_id="business-a")
    tickets = []
    def setup(events, idem, purchases):
        nonlocal registry, event_id, context, other_id
        owner_access(events, "tenant-a", "business-a", True)
        route = owner_commands(events, idem, "tenant-a", "business-a")
        event_id = create_webinar(route, events, "tenant-a", "business-a").event_id
        registry = EventLandingRegistry(event_store=events, idempotency_store=idem, lead_registry=purchases.leads)
        context = dict(leads=purchases.leads, customers=purchases.customers, programs=purchases.programs,
            invoices=purchases.invoices, orders=purchases.orders,
            conversations=ConversationRegistry(event_store=events, idempotency_store=idem, customer_registry=purchases.customers),
            messages=MessageRegistry(event_store=events, idempotency_store=idem))
        from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
        registry.commercial_ingress = CommercialIngressCoordinator(**{k: context[k] for k in ("customers","leads","messages","conversations")})
        registry.commercial_context = CommercialJourneyContextReader(**context)
        registry.create(**scope, event_id=event_id, webinar=True, content=_content("Webinar"),
                        source="manual", actor_id="owner-a", idempotency_key="page")
        registry.transition(**scope, event_id=event_id, action="publish", expected_revision=1,
                            actor_id="owner-a", idempotency_key="publish")
        for char in ("a", "b"):
            receipt = registry.register(**scope, event_id=event_id, email=char+"@example.org",
                                        participant_key=char*64, consent=True, idempotency_key=char)
            tickets.append(receipt["registration_id"].split(":")[1]+"."+char*64)
        route("/event_create Другая встреча | 2090-02-02 19:00 | Europe/Moscow")
        from application.business_flows import public_events
        from application.business_flows.projection import flow_payloads
        other, = [v for v in public_events.replay(flow_payloads(events, tenant_id="tenant-a", event_type="event_series@v1")).events.values()
                  if v.event_id != event_id]
        other_id = other.event_id
        registry.create(**scope, event_id=other_id, webinar=True, content=_content("Other"), source="manual",
                        actor_id="owner-a", idempotency_key="page-other")
        registry.transition(**scope, event_id=other_id, action="publish", expected_revision=1,
                            actor_id="owner-a", idempotency_key="publish-other")
        registry.register(**scope, event_id=other_id, email="a@example.org", participant_key="c"*64,
                          consent=True, idempotency_key="other-registration")
        return next(r["inquiry"]["lead_id"] for r in registry.registration_links(**scope, event_id=event_id)
                    if r["registration_id"].endswith(tickets[0][:64]))

    registry = event_id = context = other_id = None
    from contextlib import ExitStack
    stack = ExitStack()
    request.addfinalizer(stack.close)
    e = environment(setup, data_dir=tmp_path if durable else None, stack=stack)
    registry.commercial_context = CommercialJourneyContextReader(**context, checkouts=e.checkout, paid_access=e.paid_access)
    app, owner, alien = commercial_app(tmp_path, e, registry)
    with TestClient(app, base_url="https://testserver") as client:
        endpoint = "/public-site/events/tenant-a/business-a/" + event_id + "/participant"
        def orders(index=0):
            return client.post(endpoint, json={"ticket": tickets[index], "action": "purchases"}).json()["orders"]
        assert orders(1) == []
        assert orders()[0]["checkout_url"] == e.session.checkout_url
        assert "lessons" not in orders()[0]
        headers = {"X-API-Key": owner}
        base = "/business-workspace/commercial/orders/" + e.order.order_id
        result_path = "/business-workspace/event-landings/" + event_id + "/commercial-results"
        other_path = "/business-workspace/event-landings/" + other_id + "/commercial-results"
        def results():
            r = client.get(result_path, headers=headers)
            assert r.status_code == 200, r.text
            return r.json()
        before = results()
        assert before["verified_capture_minor_by_currency"] == before["current_eligible_minor_by_currency"] == {}
        first, = [row for row in before["registrations"] if row["orders"]]
        assert first["origin_status"] == "verified_event_registration"
        assert first["orders"][0]["order_id"] == e.order.order_id
        second = client.get(other_path, headers=headers).json()
        assert second["registrations"][0]["lead_id"] != first["lead_id"]
        assert second["registrations"][0]["orders"] == []
        assert client.get(result_path, headers={"X-API-Key": alien}).status_code == 404
        assert client.post(base + "/reconcile", headers=headers, json={}).json()["provider_verified"]
        assert orders()[0]["status"] == "paid"
        captured = results()
        assert captured["verified_capture_minor_by_currency"] == captured["current_eligible_minor_by_currency"] == {"RUB": e.order.amount_minor}
        assert captured["consent_scope"] == "registration_only" and captured["external_conversion_sent"] is False
        assert captured["costs_verified"] is False and captured["profit_minor"] is None
        enroll = "/business-workspace/programs/" + e.program["id"] + "/enrollments"
        payload = {"customer_id": e.customer.customer_id, "order_id": e.order.order_id}
        assert client.post(enroll, headers=headers, json={**payload, "order_id":"wrong"}).status_code == 409
        assert not e.programs.list_enrollments(**scope, program_id=e.program["id"])
        assert client.post(enroll, headers=headers, json=payload).json()["commercial_order_id"] == e.order.order_id
        assert orders()[0]["lessons"][0]["content_ref"] == "Lesson text"
        assert orders(1) == []
        e.reversal["reversed"] = True
        assert "lessons" not in orders()[0] and "checkout_url" not in orders()[0]
        reversed_result = results()
        assert reversed_result["verified_capture_minor_by_currency"] == {"RUB": e.order.amount_minor}
        assert reversed_result["current_eligible_minor_by_currency"] == {}
        assert client.post(endpoint, json={"ticket": tickets[0], "action": "cancel"}).status_code == 200
        cancelled = results()
        assert next(row for row in cancelled["registrations"] if row["orders"])["registration_status"] == "cancelled"
        assert cancelled["verified_capture_minor_by_currency"] == reversed_result["verified_capture_minor_by_currency"]
        assert e.psp.calls == 1


def commercial_app(tmp_path, e, registry=None, *, strict=False):
    from adapters.api.fastapi.public_site_routes import register_public_site_routes
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="commercial-phase18")
    policy = ApiKeyPolicy(store=keys)
    _, owner = policy.issue_owner_session(
        tenant_id="tenant-a", business_id="business-a", subject="owner-a",
    )
    _, alien = policy.issue_owner_session(
        tenant_id="tenant-a", business_id="business-b", subject="owner-b",
    )
    auth = AuthDependencyBundle(
        auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(
            audit_path=tmp_path / "security-audit.jsonl",
        ).api_surface_guard,
    )
    router = APIRouter()
    register_business_workspace_commercial_routes(
        router=router, auth_bundle=auth, purchases=e.purchases,
        checkout=e.checkout, settlement=e.settlement,
        event_store=e.events if strict else None, paid_access=e.paid_access if strict else None,
    )
    register_business_workspace_program_routes(
        router=router, auth_bundle=auth, programs=e.programs,
    )
    if registry:
        from adapters.api.fastapi.business_workspace_event_landing_routes import (
            register_business_workspace_event_landing_routes,
        )
        register_business_workspace_event_landing_routes(router=router, auth_bundle=auth, event_landing_registry=registry)
        register_public_site_routes(router=router, enforce_public_security=lambda **kw: None, event_landing_registry=registry)
    app = FastAPI()
    app.include_router(router)
    return app, owner, alien


def test_signed_historical_capture_survives_credit_reopen_and_reconcile(tmp_path, monkeypatch):
    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.integration.api.test_phase18_webinar_participant_journey import owner_access

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("BAI_ORDER_PAYMENT_STORY_ENABLED", "1")
    monkeypatch.setenv("BAI_COMMERCIAL_RECONCILIATION_ENABLED", "1")
    store = SqliteEventStore(str(tmp_path / "events.sqlite"))
    claims = SQLiteIdempotencyStore(tmp_path / "idempotency.sqlite")
    with store:
        e = environment(events=store, idem=claims)
        for business, actor in (("business-a", "owner-a"), ("business-b", "owner-b")):
            OrganizationRegistry(event_store=store, idempotency_store=claims).create(
                tenant_id="tenant-a", business_id=business, organization_id=business,
                name=business, idempotency_key="org-" + business)
            owner_access(store, "tenant-a", business, True, actor=actor)
        app, owner, alien = commercial_app(tmp_path, e, strict=True)
        headers, other = {"X-API-Key": owner}, {"X-API-Key": alien}
        metrics = "/business-workspace/commercial/funnel-metrics"
        detail = "/business-workspace/commercial/orders/" + e.order.order_id
        proof = dict(**e.scope, invoice_id=e.order.invoice_id, provider_name=e.session.provider_name,
                     external_reference=e.session.external_reference)
        with TestClient(app, base_url="https://testserver") as client:
            assert client.get(metrics, headers=headers).json()["verified_gross_captured_minor_by_currency"] == {}
            capture = client.post(detail + "/reconcile", headers=headers, json={})
            assert capture.status_code == 200, capture.text
            assert capture.json()["attribution"]["payload"]["verified"]
            assert client.post(detail + "/reconcile", headers=headers, json={}).json() == capture.json()
            before = client.get(metrics, headers=headers).json()
            assert before["verified_gross_captured_minor_by_currency"] == {"RUB": e.order.amount_minor}
            assert before["currently_eligible_order_count"] == 1
            assert e.invoices.has_verified_commercial_settlement(**proof)
            e.invoices.credit(**e.scope, invoice_id=e.order.invoice_id, idempotency_key="credit")
            assert not e.invoices.has_verified_commercial_settlement(**proof)
        assert e.psp.calls == 1 and e.verifier.calls == 2

    # Close and reopen the actual persistent event DB. No provider reversal
    # authority is available, so historical reporting must not call it.
    with store:
        e.reversal["available"] = False
        assert e.invoices.verified_commercial_payment_id(**proof) == e.verifier.evidence.evidence_id
        assert e.invoices.verified_commercial_payment_id(**{**proof, "external_reference": "different"}) is None
        original_facts = list(store.iter_events(tenant_id="tenant-a", start_ms=0))
        # The accepted #618 funnel reports a request-time observation clock. Freeze only
        # that read-model clock so the unchanged full-response assertion tests state,
        # not wall-clock elapsed time while running the expensive signed HTTP sequence.
        import time

        from adapters.api.fastapi import business_workspace_commercial_routes as routes
        instant = time.time_ns()
        monkeypatch.setattr(routes, "time", SimpleNamespace(time_ns=lambda: instant))
        with TestClient(app, base_url="https://testserver") as client:
            after = client.get(metrics, headers=headers)
            assert after.status_code == 200, after.text
            assert after.json()["verified_gross_captured_minor_by_currency"] == before["verified_gross_captured_minor_by_currency"]
            assert after.json()["externally_verified_order_count"] == 1
            assert after.json()["currently_eligible_order_count"] == 0
            assert after.json()["verified_refunded_minor_by_currency"] is None
            assert after.json()["verified_net_minor_by_currency"] is None
            assert client.get(metrics, headers=other).json()["verified_gross_captured_minor_by_currency"] == {}
            assert client.get(metrics).status_code == 401
            row = client.get(detail, headers=headers).json()
            assert row["invoice_status"] == "credited" and row["provider_verified"] and not row["current_payment_eligible"]
            assert row["story"]["state"] == "reversed" and not row["story"]["counts_as_revenue"]
            assert client.get(detail, headers=other).status_code == 404
            audit = client.get("/business-workspace/commercial/reconciliation", headers=headers).json()
            assert audit["clean"] and audit["psp_verified"] == 1
            assert not e.paid_access.require_access(**e.scope, program_id=e.program["id"], customer_id=e.customer.customer_id)
            assert e.verifier.calls == 2
            # Explicit reconciliation, not a new order or payment mutation.
            e.verifier.evidence = replace(e.verifier.evidence, status="refunded")
            receipt = client.post(detail + "/reconcile", headers=headers, json={})
            assert receipt.status_code == 200, receipt.text
            payload = receipt.json()
            assert payload["billing_status"] == "credited" and payload["provider_verified"]
            assert payload["provider_status"] == "refunded"
            assert payload["attribution"]["payload"]["chain"]["payment"] == e.verifier.evidence.evidence_id
            assert not payload["attribution"]["payload"]["verified"]
            assert payload["outcome_attribution"]["payload"]["chain"]["payment"] == "psp-proof-one"
            assert not payload["outcome_attribution"]["payload"]["verified"]
            assert client.post(detail + "/reconcile", headers=headers, json={}).json() == payload
            assert client.get(metrics, headers=headers).json() == after.json()
            assert client.post(detail + "/reconcile", headers=other, json={}).status_code == 404
            owner_access(store, "tenant-a", "business-a", False)
            assert client.get(metrics, headers=headers).status_code == 403
        assert e.psp.calls == 1 and e.verifier.calls == 4
        after_facts = list(store.iter_events(tenant_id="tenant-a", start_ms=0))
        assert [x for x in after_facts if x["event_type"] != "admin_role_set"] == [
            x for x in original_facts if x["event_type"] != "admin_role_set"]
        assert sum((x.get("payload") or {}).get("fact_type") == "invoice.payment_recorded" for x in after_facts) == 1


@pytest.mark.parametrize("paid", [0, 100, 120000])
def test_credit_without_verified_whole_capture_never_creates_payment_evidence(paid):
    e = environment()
    if paid:
        e.invoices.record_payment(**e.scope, invoice_id=e.order.invoice_id,
                                  amount_minor=paid, idempotency_key="manual")
    e.invoices.credit(**e.scope, invoice_id=e.order.invoice_id, idempotency_key="credit")
    assert e.invoices.verified_commercial_payment_id(
        **e.scope, invoice_id=e.order.invoice_id, provider_name=e.session.provider_name,
        external_reference=e.session.external_reference) is None
    assert not e.paid_access.require_access(**e.scope, program_id=e.program["id"], customer_id=e.customer.customer_id)
    with pytest.raises(RuntimeError, match="commercial_settlement_"):
        e.settlement.reconcile(**e.scope, order_id=e.order.order_id)
