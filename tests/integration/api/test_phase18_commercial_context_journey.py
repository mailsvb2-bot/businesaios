"""Real canonical sales snapshot: no PII, no stale AI actions, no false payments."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from billing.invoice_registry import InvoiceRegistry
from contracts.messaging_event_identity import MessageDirection, MessageIdentity
from core.offers.offer_types import OfferSummary
from crm.customer_registry import CustomerRegistry
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.messaging.conversation_registry import ConversationRegistry
from runtime.messaging.message_registry import MessageRegistry
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from security.secret_vault import InMemorySecretVault


class Offers:
    def resolve(self, *, key):
        return SimpleNamespace(id="catalog@v1", list_offers=lambda: [OfferSummary(
            offer_id="verified", title="Published", base_price_rub=400,
            meta={"program_id": key.product_id, "business_id": key.business_id},
        )])


def _build(events=None, *, verified_ingress=False, scope=None):
    events, claims = (MemoryEventStore() if events is None else events), InMemoryIdempotencyStore()
    scope = scope or dict(tenant_id="tenant-a", business_id="business-a")
    customers = CustomerRegistry(event_store=events, idempotency_store=claims,
                                 pii_vault=InMemorySecretVault())
    customer = customers.ensure_customer_identity(
        **scope, channel="telegram", external_subject="123",
    ).customer
    conversations = ConversationRegistry(event_store=events, idempotency_store=claims,
                                         customer_registry=customers)
    conversation = conversations.ensure_ingress(
        **scope, customer_id=customer.customer_id, channel="telegram",
        route_ref="chat:123", contact_id="message:1",
    )
    messages = MessageRegistry(event_store=events, idempotency_store=claims)
    first = messages.record(
        identity=MessageIdentity(message_id="message:1", **scope, channel="telegram",
                                 direction=MessageDirection.INBOUND),
        customer_id=customer.customer_id, conversation_id=conversation.conversation_id,
    )
    leads = LeadRegistry(event_store=events, idempotency_store=claims)
    if verified_ingress:
        from application.commerce.phase18_commercial_ingress import CommercialIngressCoordinator
        receipt = CommercialIngressCoordinator(customers=customers, conversations=conversations,
            messages=messages, leads=leads).ensure_verified_ingress(**scope, customer_id=customer.customer_id,
                conversation_id=conversation.conversation_id, message_id=first.message_id, channel="telegram")
        lead = leads.get(**scope, lead_id=receipt.lead_id)
    else:
        lead = leads.create(**scope, lead_id="canonical-lead", idempotency_key="create-lead",
            customer_id=customer.customer_id, conversation_id=conversation.conversation_id,
            channel="telegram", source="telegram", status="new")
    programs = ProgramPublicationRegistry(event_store=events, idempotency_store=claims,
                                          customer_registry=customers)
    published = programs.publish(
        access_mode="paid",
        **scope, actor_id="owner", title="Course", idempotency_key="create-program",
        lessons=[{"title": "Start", "content_kind": "text", "content_ref": "Material"}],
    )
    orders = OrderStore(event_store=events)
    invoices = InvoiceRegistry(event_store=events, idempotency_store=claims)
    context = CommercialJourneyContextReader(
        leads=leads, customers=customers, conversations=conversations,
        messages=messages, programs=programs, orders=orders, invoices=invoices,
    )
    purchase = CommercialProgramPurchaseService(
        leads=leads, customers=customers, programs=programs,
        offers=Offers(), orders=orders, invoices=invoices,
    )
    return locals()


def test_snapshot_detects_message_price_invoice_and_stage_changes():
    ctx = _build()
    scope = ctx["scope"]
    service = ctx["context"]
    lead_id = ctx["lead"].lead_id
    before = service.read(**scope, lead_id=lead_id)
    assert before.inbound_message_count == 1
    assert before.latest_message_id == ctx["first"].message_id
    assert before.sales_stage == "new"
    assert before.active_program_ids == (ctx["published"]["id"],)
    assert before.orders == ()
    assert before.can_prepare_offer is True
    assert service.require_current(**scope, lead_id=lead_id,
                                   expected_fingerprint=before.context_fingerprint) == before

    ctx["leads"].update(**scope, lead_id=lead_id, status="qualified",
                        idempotency_key="qualify")
    with pytest.raises(RuntimeError, match="commercial_context_stale_decision"):
        service.require_current(**scope, lead_id=lead_id,
                                expected_fingerprint=before.context_fingerprint)
    new_stage = service.read(**scope, lead_id=lead_id)
    assert new_stage.sales_stage == "qualified"

    order = ctx["purchase"].prepare_purchase(
        **scope, lead_id=lead_id, customer_id=ctx["customer"].customer_id,
        program_id=ctx["published"]["id"], offer_id="verified",
        idempotency_key="buy-program",
    )
    with_order = service.read(**scope, lead_id=lead_id)
    assert len(with_order.orders) == 1
    snapshot_order = with_order.orders[0]
    assert snapshot_order.order_id == order.order_id
    assert snapshot_order.billing_status == "issued"
    assert snapshot_order.external_payment_verified is False
    assert snapshot_order.delivery_verified is False
    assert snapshot_order.paid_minor == 0
    ctx["invoices"].record_payment(**scope, invoice_id=order.invoice_id,
                                   amount_minor=order.amount_minor, idempotency_key="settled")
    after_invoice = service.read(**scope, lead_id=lead_id)
    assert after_invoice.context_fingerprint != with_order.context_fingerprint
    assert after_invoice.orders[0].billing_status == "paid"
    assert after_invoice.orders[0].external_payment_verified is False


def test_snapshot_rejects_foreign_lead_and_closed_conversation():
    ctx = _build()
    scope, reader = ctx["scope"], ctx["context"]
    lead = ctx["lead"]
    with pytest.raises(LookupError):
        reader.read(tenant_id="tenant-a", business_id="business-b", lead_id=lead.lead_id)
    expected = reader.read(**scope, lead_id=lead.lead_id)
    ctx["leads"].archive(**scope, lead_id=lead.lead_id, idempotency_key="archive")
    with pytest.raises(RuntimeError, match="commercial_context_customer_or_conversation_closed"):
        reader.require_current(**scope, lead_id=lead.lead_id,
                               expected_fingerprint=reader.read(**scope, lead_id=lead.lead_id).context_fingerprint)
    with pytest.raises(RuntimeError, match="commercial_context_stale_decision"):
        reader.require_current(**scope, lead_id=lead.lead_id,
                               expected_fingerprint=expected.context_fingerprint)


def test_canonical_funnel_advisory_uses_live_customer_and_order_facts_not_fake_payment():
    ctx = _build()
    reader, scope, lead = ctx["context"], ctx["scope"], ctx["lead"]
    first = reader.read_funnel_advisory(**scope, lead_id=lead.lead_id)
    assert first["derived_stage"] == "engaged"
    assert first["advisory_only"] is True
    assert first["externally_verified_payment"] is False
    ctx["leads"].update(**scope, lead_id=lead.lead_id, status="qualified",
                        idempotency_key="advisory-stage-qualified")
    qualified = reader.read_funnel_advisory(**scope, lead_id=lead.lead_id)
    assert qualified["derived_stage"] == "qualified"
    assert qualified["context_fingerprint"] != first["context_fingerprint"]
    order = ctx["purchase"].prepare_purchase(
        **scope, lead_id=lead.lead_id, customer_id=ctx["customer"].customer_id,
        program_id=ctx["published"]["id"], offer_id="verified",
        idempotency_key="advisory-create-order",
    )
    ctx["invoices"].record_payment(**scope, invoice_id=order.invoice_id,
                                   amount_minor=order.amount_minor,
                                   idempotency_key="advisory-unverified-invoice")
    after = reader.read_funnel_advisory(**scope, lead_id=lead.lead_id)
    assert after["has_order"] is True
    assert after["externally_verified_payment"] is False
    assert after["derived_stage"] != "won"
    with pytest.raises(LookupError):
        reader.read_funnel_advisory(
            tenant_id=scope["tenant_id"], business_id="foreign-business",
            lead_id=lead.lead_id,
        )



@pytest.mark.parametrize(
    ("signals", "reason", "priority"),
    [
        ({"sensitive_context": True, "human_requested": True}, "sensitive_context", "urgent"),
        ({"human_requested": True}, "explicit_human_request", "high"),
        ({"pricing_exception": True}, "pricing_exception", "high"),
        ({"failed_attempts": 2}, "repeated_failure", "high"),
        ({"negative_sentiment": True}, "negative_sentiment", "normal"),
        ({"model_confidence": 0.5}, "low_confidence", "normal"),
    ],
)
def test_clientplatform_sales_handoff_uses_canonical_operator_contract(signals, reason, priority):
    ctx = _build()
    scope = ctx["scope"]
    reader = ctx["context"]
    before = reader.read(**scope, lead_id=ctx["lead"].lead_id)
    review = reader.evaluate_sales_engagement(
        **scope, lead_id=ctx["lead"].lead_id,
        expected_fingerprint=before.context_fingerprint,
        model_confidence=signals.pop("model_confidence", 0.98), **signals,
    )
    assert review["handoff_reason"] == reason
    assert review["handoff_priority"] == priority
    assert review["handoff"]["operator_required"] is True
    assert review["handoff"]["handoff_state"] == "awaiting_operator"
    assert review["handoff"]["decision_id"] == before.context_fingerprint
    assert review["outreach_suppressed"] is True
    assert review["followup_queued"] is False
    assert review["operator_handoff_persisted"] is False
    assert review["message_sent"] is False


def test_sales_followup_candidate_is_not_a_message_send_or_approval():
    ctx = _build()
    scope = ctx["scope"]
    reader = ctx["context"]
    before = reader.read(**scope, lead_id=ctx["lead"].lead_id)
    decision = reader.evaluate_sales_engagement(
        **scope, lead_id=ctx["lead"].lead_id,
        expected_fingerprint=before.context_fingerprint,
        model_confidence=0.99,
    )
    assert decision["followup_candidate"] is True
    assert decision["message_sent"] is False
    assert decision["followup_queued"] is False
    assert decision["manual_approval_required"] is True
    opted_out = reader.evaluate_sales_engagement(
        **scope, lead_id=ctx["lead"].lead_id,
        expected_fingerprint=before.context_fingerprint,
        model_confidence=0.99, customer_opted_out=True,
    )
    assert opted_out["followup_candidate"] is False
    assert opted_out["handoff"] is None
    assert opted_out["suppression_reason"] == "customer_opt_out"
    ctx["purchase"].prepare_purchase(
        **scope, lead_id=ctx["lead"].lead_id,
        customer_id=ctx["customer"].customer_id,
        program_id=ctx["published"]["id"], offer_id="verified",
        idempotency_key="followup-existing-order",
    )
    with pytest.raises(RuntimeError, match="commercial_context_stale_decision"):
        reader.evaluate_sales_engagement(
            **scope, lead_id=ctx["lead"].lead_id,
            expected_fingerprint=before.context_fingerprint,
            model_confidence=0.99,
        )
    after = reader.read(**scope, lead_id=ctx["lead"].lead_id)
    new_review = reader.evaluate_sales_engagement(
        **scope, lead_id=ctx["lead"].lead_id,
        expected_fingerprint=after.context_fingerprint,
        model_confidence=0.99,
    )
    assert new_review["suppression_reason"] == "existing_order_requires_billing_truth"


@pytest.mark.parametrize("input_overrides", [
    {"model_confidence": float("nan")},
    {"model_confidence": float("inf")},
    {"model_confidence": -0.1},
    {"model_confidence": 1.1},
    {"model_confidence": True},
    {"failed_attempts": -1},
    {"failed_attempts": True},
    {"human_requested": 1},
    {"customer_opted_out": "yes"},
])
def test_sales_engagement_rejects_invalid_model_and_flags(input_overrides):
    ctx = _build()
    scope = ctx["scope"]
    reader = ctx["context"]
    before = reader.read(**scope, lead_id=ctx["lead"].lead_id)
    with pytest.raises(ValueError):
        reader.evaluate_sales_engagement(
            **scope, lead_id=ctx["lead"].lead_id,
            expected_fingerprint=before.context_fingerprint,
            **({"model_confidence": 0.99} | input_overrides),
        )


def test_sales_engagement_never_exposes_foreign_business_context():
    ctx = _build()
    before = ctx["context"].read(**ctx["scope"], lead_id=ctx["lead"].lead_id)
    with pytest.raises(LookupError):
        ctx["context"].evaluate_sales_engagement(
            tenant_id="tenant-a", business_id="foreign-business",
            lead_id=ctx["lead"].lead_id,
            expected_fingerprint=before.context_fingerprint,
            model_confidence=0.99,
        )



def test_canonical_inbound_count_does_not_include_outbound_messages():
    ctx = _build()
    scope = ctx["scope"]
    before = ctx["context"].read(**scope, lead_id=ctx["lead"].lead_id)
    assert before.inbound_message_count == 1
    sent = ctx["messages"].record(
        identity=MessageIdentity(
            message_id="outbound-after-inbound", **scope,
            channel="telegram", direction=MessageDirection.OUTBOUND,
        ),
        customer_id=ctx["customer"].customer_id,
        conversation_id=ctx["conversation"].conversation_id,
    )
    after = ctx["context"].read(**scope, lead_id=ctx["lead"].lead_id)
    assert after.inbound_message_count == 1
    assert after.latest_message_id == sent.message_id
    assert after.context_fingerprint != before.context_fingerprint


def test_context_reads_durable_checkout_and_verified_capture_without_inventing_delivery(monkeypatch, tmp_path):
    from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
    from billing.payment_provider_contract import PaymentCheckoutSession
    from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence

    ctx = _build(verified_ingress=True)
    scope = ctx["scope"]
    lead_id = ctx["lead"].lead_id
    order = ctx["purchase"].prepare_purchase(
        **scope, lead_id=lead_id, customer_id=ctx["customer"].customer_id,
        program_id=ctx["published"]["id"], offer_id="verified", idempotency_key="capture-order",
    )
    def create(request):
        return PaymentCheckoutSession(tenant_id=request.tenant_id, provider_name="sandbox",
            external_reference="capture-ref", checkout_url="https://sandbox.example/pay",
            status="pending", amount_minor=request.amount_minor, currency=request.currency)
    checkout = CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],
        payment_adapter=SimpleNamespace(create_checkout=create), event_store=ctx["events"],
        idempotency_store=ctx["claims"])
    reader = CommercialJourneyContextReader(leads=ctx["leads"], customers=ctx["customers"],
        conversations=ctx["conversations"], messages=ctx["messages"], programs=ctx["programs"],
        orders=ctx["orders"], invoices=ctx["invoices"], checkouts=checkout)
    before = reader.read(**scope, lead_id=lead_id)
    checkout.open_checkout(**scope, order_id=order.order_id)
    pending = reader.read(**scope, lead_id=lead_id)
    assert pending.context_fingerprint != before.context_fingerprint
    assert pending.orders[0].checkout_created and not pending.orders[0].external_payment_verified
    proof = ProviderSettlementEvidence(provider_name="sandbox", merchant_id="merchant",
        external_reference="capture-ref", order_id=order.order_id, invoice_id=order.invoice_id,
        **scope, currency=order.currency, amount_minor=order.amount_minor, status="succeeded",
        evidence_id="capture-proof")
    settlement = CommercialSettlementReconciler(purchases=ctx["purchase"], checkouts=checkout,
        payment_verifier=SimpleNamespace(fetch_settlement_evidence=lambda **kwargs: proof),
        configured_merchant_id="merchant")
    settlement.reconcile(**scope, order_id=order.order_id)
    after = reader.read(**scope, lead_id=lead_id)
    assert after.context_fingerprint != pending.context_fingerprint
    assert after.orders[0].external_payment_verified is True
    assert after.orders[0].delivery_verified is False
    advisory = reader.read_funnel_advisory(**scope, lead_id=lead_id)
    assert advisory["externally_verified_payment"] is True
    assert advisory["current_non_reversal_verified"] is False
    assert advisory["derived_stage"] != "won"
    assert settlement.reconcile(**scope, order_id=order.order_id).provider_verified
    assert reader.read(**scope, lead_id=lead_id) == after

    from application.commerce.phase18_commercial_access import CanonicalPaidProgramAccess

    reversal = {"reversed": False, "available": True}
    def reversal_reader(**kwargs):
        assert kwargs == {**scope, "order_id": order.order_id, "invoice_id": order.invoice_id}
        if not reversal["available"]:
            raise RuntimeError("reversal_unavailable")
        return reversal["reversed"]
    access = CanonicalPaidProgramAccess(purchases=ctx["purchase"], checkouts=checkout,
        reversal_reader=reversal_reader)
    governed = CommercialJourneyContextReader(leads=ctx["leads"], customers=ctx["customers"],
        conversations=ctx["conversations"], messages=ctx["messages"], programs=ctx["programs"],
        orders=ctx["orders"], invoices=ctx["invoices"], checkouts=checkout, paid_access=access)
    paid = governed.read(**scope, lead_id=lead_id)
    assert paid.orders[0].current_payment_eligible
    assert governed.read_funnel_advisory(**scope, lead_id=lead_id)["derived_stage"] == "won"

    ctx["programs"].bind_paid_access_authority(access)
    program_id = ctx["published"]["id"]
    enrollment = ctx["programs"].enroll_customer(
        **scope, actor_id="owner", program_id=program_id,
        customer_id=ctx["customer"].customer_id,
    )
    assert enrollment["commercial_order_id"] == order.order_id
    lesson = dict(**scope, program_id=program_id, enrollment_id=enrollment["id"],
                  lesson_position=1)
    sent_at = enrollment["enrolled_at_ms"] + 1
    ctx["programs"].record_provider_acceptance(
        **lesson, provider_key="telegram", approval_id="approval-1",
        decision_id="send-decision", provider_message_id="provider-msg-1",
        history_id="history-1", recorded_at_ms=sent_at,
    )
    assert not governed.read(**scope, lead_id=lead_id).orders[0].delivery_verified
    completion = dict(**lesson, attested_by="owner", decision_id="completion-decision",
                      recorded_at_ms=sent_at + 1)
    result = ctx["programs"].record_lesson_completion(**completion)
    assert ctx["programs"].record_lesson_completion(**completion) == result
    fulfilled = governed.read(**scope, lead_id=lead_id)
    assert fulfilled.orders[0].delivery_verified
    assert fulfilled.orders[0].order_status == "fulfilled"
    assert fulfilled.context_fingerprint != paid.context_fingerprint
    assert ctx["orders"].get_order_specialization(
        **scope, order_id=order.order_id,
    )["fulfilment_evidence"]["receipt_id"] == enrollment["id"]
    envelope = access.outcome_attribution(**scope, order_id=order.order_id, origin_reader=governed.inquiry_origin)
    assert envelope["kind"] == "attribution_result"
    attribution = envelope["payload"]
    assert attribution["chain"]["payment"] == "capture-proof"
    assert attribution["chain"]["outcome"] == enrollment["id"]
    assert attribution["verified"] is True
    assert attribution["causality_level"] == "correlated"
    assert attribution["learning_eligible"] is False
    assert set(attribution["learning_blockers"]) == {"goal", "decision", "action", "canonical_reward_binding_unavailable"}
    assert attribution["chain"]["interaction"] == ctx["first"].message_id
    assert attribution["first_party_origin"] == {"lead_id": lead_id, "status": "verified_first_party", "channel": "telegram",
        "interaction_id": ctx["first"].message_id, "observed_at_ms": ctx["first"].created_at_ms}
    assert attribution["financial_evidence"] == {"currency": order.currency, "verified_capture_minor": order.amount_minor,
        "current_eligible_minor": order.amount_minor, "readiness_reason": "ready_for_governed_execution",
        "verified_acquisition_cost_minor": None, "profit_minor": None}
    assert attribution["conversion_export"]["sent"] is False
    assert attribution["conversion_export"]["status"] == "blocked"
    assert set(attribution["conversion_export"]["missing"]) == {
        "verified_provider_click_identity", "conversion_export_consent", "configured_conversion_export_destination"}
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle

    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-attribution"))
    _, owner = policy.issue_owner_session(**scope, subject="owner")
    _, alien = policy.issue_owner_session(tenant_id=scope["tenant_id"], business_id="foreign", subject="foreign")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    from application.organization.registry import OrganizationRegistry
    from tests.support.owner_access import owner_access
    for business, actor in ((scope["business_id"], "owner"), ("foreign", "foreign")):
        OrganizationRegistry(event_store=ctx["events"], idempotency_store=ctx["claims"]).create(
            tenant_id=scope["tenant_id"], business_id=business, organization_id=business, name=business, idempotency_key="org-"+business)
        owner_access(ctx["events"], scope["tenant_id"], business, True, actor=actor)
    router = APIRouter()
    register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=ctx["purchase"],
                                                 checkout=checkout, paid_access=access, settlement=settlement, context_reader=governed, event_store=ctx["events"])
    app = FastAPI()
    app.include_router(router)
    http = TestClient(app, base_url="https://testserver")
    base = "/business-workspace/commercial"
    url = base + "/orders/" + order.order_id + "/attribution"
    headers = {"X-API-Key": owner}
    assert http.get(url).status_code == 401
    assert http.get(url, headers={"X-API-Key": alien}).status_code == 404
    owner_view = http.get(url, headers=headers).json()
    cost = owner_view["payload"].pop("owner_cost_statement")
    import json
    from hashlib import sha256
    anchor = {**scope, "order_id":order.order_id,"invoice_id":order.invoice_id,"program_id":program_id,
              "capture_id":"capture-proof","fulfilment_id":enrollment["id"],"amount_minor":order.amount_minor,"currency":order.currency}
    assert cost == {"anchor":sha256(json.dumps(anchor,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest(),
                    "statement_id":None,"statement_decision_id":None,"inputs":None,"current":False,"owner_cost_minor":None,
                    "owner_attested_contribution_minor":None,"available_expenses":[],"independent_profit_verified":False,
                    "action":{**scope,"actor_id":"owner"}}
    assert owner_view == envelope
    metrics = http.get(base + "/funnel-metrics", headers=headers).json()
    assert metrics["current_eligible_minor_by_currency"] == {order.currency: order.amount_minor}
    assert metrics["verified_gross_captured_minor_by_currency"] == {order.currency: order.amount_minor}
    assert metrics["order_review_by_blocker"] == {}
    monkeypatch.setenv("BAI_ORDER_PAYMENT_STORY_ENABLED", "1")
    assert http.get(base + "/orders/" + order.order_id, headers=headers).json()["story"]["counts_as_revenue"]

    def absent_enrollment(**_):
        raise KeyError("program_enrollment_not_found")

    with monkeypatch.context() as missing:
        missing.setattr(ctx["programs"], "get_enrollment", absent_enrollment)
        missing_outcome = access.outcome_attribution(**scope, order_id=order.order_id)["payload"]
        assert missing_outcome["chain"]["payment"] == "capture-proof"
        assert not missing_outcome["chain"]["outcome"]
        assert "outcome" in missing_outcome["learning_blockers"]
        assert not missing_outcome["verified"] and not missing_outcome["learning_eligible"]
        missing_delivery = governed.read(**scope, lead_id=lead_id)
        assert missing_delivery.orders[0].external_payment_verified
        assert not missing_delivery.orders[0].delivery_verified
        assert missing_delivery.context_fingerprint != fulfilled.context_fingerprint
    with monkeypatch.context() as mismatch:
        mismatch.setattr(ctx["programs"], "commercial_completion_evidence",
                         lambda **_: {"receipt_id": "unrelated-enrollment"})
        assert not governed.read(**scope, lead_id=lead_id).orders[0].delivery_verified
        assert not access.outcome_attribution(**scope, order_id=order.order_id)["payload"]["chain"]["outcome"]
    reversal["reversed"] = True
    assert access.outcome_attribution(**scope, order_id=order.order_id)["payload"]["verified"] is False
    refunded = http.get(url, headers=headers).json()["payload"]
    assert refunded["verified"] is False
    assert refunded["first_party_origin"] == attribution["first_party_origin"]
    assert refunded["financial_evidence"]["verified_capture_minor"] == order.amount_minor
    assert refunded["financial_evidence"]["current_eligible_minor"] is None
    assert refunded["financial_evidence"]["profit_minor"] is None
    assert refunded["conversion_export"]["sent"] is False
    metrics = http.get(base + "/funnel-metrics", headers=headers).json()
    assert metrics["verified_gross_captured_minor_by_currency"] == {order.currency: order.amount_minor}
    assert metrics["current_eligible_minor_by_currency"] == {}
    assert metrics["order_review_by_blocker"] == {"payment_reversed_or_disputed": {
        "order_ids": [order.order_id], "verified_minor_by_currency": {order.currency: order.amount_minor}}}
    assert http.get(base + "/funnel-metrics", headers={"X-API-Key": alien}).json()["order_review_by_blocker"] == {}
    story = http.get(base + "/orders/" + order.order_id, headers=headers).json()["story"]
    assert story["state"] == "reversed" and story["counts_as_revenue"] is False

    # Even if the generic customer/program entitlement reports another paid
    # purchase, the existing enrollment must use its original order.
    access.require_access = lambda **_: True
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["programs"].enroll_customer(
            **scope, actor_id="owner", program_id=program_id,
            customer_id=ctx["customer"].customer_id,
        )
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        ctx["programs"].lesson_send_plan(
            **lesson, channel="telegram",
        )
    reversed_context = governed.read(**scope, lead_id=lead_id)
    assert reversed_context.context_fingerprint != paid.context_fingerprint
    assert reversed_context.orders[0].external_payment_verified
    assert not reversed_context.orders[0].current_payment_eligible
    assert governed.read_funnel_advisory(**scope, lead_id=lead_id)["derived_stage"] != "won"
    reversal["available"] = False
    with pytest.raises(RuntimeError, match="reversal_unavailable"):
        governed.read(**scope, lead_id=lead_id)


def test_program_completion_preserves_canonical_provider_receipt_lineage():
    ctx = _build()
    scope = ctx["scope"]
    programs = ctx["programs"]
    program_id = ctx["published"]["id"]
    eligibility = {"active": True}
    programs.bind_paid_access_authority(SimpleNamespace(require_access=lambda **_: eligibility["active"]))
    enrollment = programs.enroll_customer(
        **scope, actor_id="owner", program_id=program_id,
        customer_id=ctx["customer"].customer_id,
    )
    lesson = dict(**scope, program_id=program_id, enrollment_id=enrollment["id"],
                  lesson_position=1)
    acceptance = dict(**lesson, provider_key="telegram", approval_id="approval-1",
                      decision_id="send-decision", provider_message_id="provider-msg-1",
                      history_id="history-1", recorded_at_ms=enrollment["enrolled_at_ms"] + 1)
    accepted = programs.record_provider_acceptance(**acceptance)
    assert programs.record_provider_acceptance(**acceptance) == accepted
    with pytest.raises(RuntimeError, match="program_lesson_provider_acceptance_provenance_conflict"):
        programs.record_provider_acceptance(**{**acceptance, "history_id": "unrelated-history"})
    completion = dict(**lesson, attested_by="owner", decision_id="completion-decision",
                      recorded_at_ms=acceptance["recorded_at_ms"] + 1)
    with pytest.raises(ValueError, match="program_lesson_completion_timestamp_invalid"):
        programs.record_lesson_completion(**{**completion, "recorded_at_ms": acceptance["recorded_at_ms"] - 1})
    eligibility["active"] = False
    with pytest.raises(RuntimeError, match="program_paid_entitlement_not_verified"):
        programs.record_lesson_completion(**completion)
    assert programs.list_lesson_completions(**{k: v for k, v in lesson.items() if k != "lesson_position"}) == []
    eligibility["active"] = True
    completed = programs.record_lesson_completion(**completion)
    assert programs.record_lesson_completion(**completion) == completed
    facts = [event["payload"] for event in ctx["events"]
             if event.get("source") == "phase18_program_lesson_completion"]
    assert len(facts) == 1
    assert facts[0]["evidence_ids"] == ["history-1"]
    ctx["customers"].archive_customer(**scope, customer_id=ctx["customer"].customer_id)
    with pytest.raises(RuntimeError, match="enrollment_customer_not_active"):
        programs.record_lesson_completion(**completion)


@pytest.mark.parametrize("channel,route", [("telegram", "123"), ("vk", "123"), ("max", "197")])
@pytest.mark.parametrize("cancel", [None, "optout", "incoming", "alias_incoming", "owner_rejected"])
@pytest.mark.parametrize("origin", ["crm", "scheduled"])
def test_web_crm_submits_real_provider_approval(tmp_path, monkeypatch, channel, route, cancel, origin):
    import json
    from datetime import UTC, datetime

    from application.business_autonomy.provider_catalog import provider_map
    from application.business_autonomy.provider_runtime_contract import ProviderSyncRunResult
    from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers
    from execution.approval_execution_gate import ApprovalExecutionGate
    from execution.approval_policy_engine import ApprovalPolicyEngine
    from governance.approval_contract import ApprovalDecision, ApprovalOutcome
    from governance.approval_store import InMemoryApprovalStore
    from governance.approval_workflow import ApprovalWorkflow
    from governance.change_control_policy import ChangeControlPolicy
    from governance.rbac_contract import RoleId
    from runtime.business_autonomy.provider_queue_execution import ProviderQueueExecutionRuntime
    from runtime.business_autonomy.provider_runtime_write_guard import ProviderRuntimeWriteGuard
    from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
    from runtime.messaging.bootstrap import _NativeProviderQueueAdapter
    from runtime.messaging.outbound_message import build_outbound_message
    from runtime.queue.job_store_sqlite import SqliteJobStore

    now = int(datetime(2027, 3, 1, 10, tzinfo=UTC).timestamp() * 1000)
    monkeypatch.setattr("time.time", lambda: now / 1000)
    monkeypatch.setenv("DELIVERY_STATE_DB_PATH", str(tmp_path / "receipt.sqlite3"))
    ctx = _build()
    scope, events = ctx["scope"], ctx["events"]
    customer = ctx["customers"].ensure_customer_identity(**scope, channel=channel, external_subject="123").customer
    conv = ctx["conversations"].ensure_ingress(**scope, customer_id=customer.customer_id,
        channel=channel, route_ref=route, contact_id="test-inbound")
    ctx["leads"].create(**scope, lead_id="verified", idempotency_key="native-lead",
        customer_id=customer.customer_id, conversation_id=conv.conversation_id, channel=channel)
    def inbound(message_id):
        ctx["messages"].record(identity=MessageIdentity(message_id=message_id, **scope, channel=channel,
            direction=MessageDirection.INBOUND), customer_id=customer.customer_id, conversation_id=conv.conversation_id)
    inbound("test-inbound")
    store = InMemoryApprovalStore()
    workflow = ApprovalWorkflow(store=store)
    gate = ApprovalExecutionGate(approval_policy_engine=ApprovalPolicyEngine(change_control_policy=ChangeControlPolicy()),
                                 approval_workflow=workflow)
    guard = ProviderRuntimeWriteGuard(approval_gate=gate, approval_store=store)
    sent, enqueued = [], []
    def transport(**kw):
        sent.append(kw)
        return ProviderSyncRunResult(kw["provider"].provider_key, "message_send", "live", "live_executed", True,
                                     {"parsed_response": {"resource_id": "external-test-id"}})

    queue_args = dict(secret_vault=InMemorySecretVault(), live_runtime=SimpleNamespace(run=transport),
                      write_guard=guard, customer_event_store=events)
    sqlite = tmp_path / "queue.sqlite3"

    class Service:
        provider_registry = SimpleNamespace(get=lambda key: provider_map()[key])
        def execute_queued_provider_sync(self, **kw):
            runtime = ProviderQueueExecutionRuntime(**queue_args, store=SqliteJobStore(sqlite))
            dispatch = runtime.enqueue_sync(provider=self.provider_registry.get(kw.pop("provider_key")),
                                            **{key: val for key, val in kw.items() if key != "worker_id"})
            if dispatch.queued:
                enqueued.append(dispatch.job_id)
            return {"dispatch": {"queued": dispatch.queued, "metadata": dispatch.metadata}, "result": None}

    def track_event(**kw):
        events.append_event({"tenant_id": scope["tenant_id"], "event_type": kw["event_type"],
            "timestamp_ms": now + len(events), "payload": kw["payload"]})
        return {"ok": True}

    def send_message(**kw):
        if kw.get("track_event_type"):
            return track_event(event_type=kw["track_event_type"], payload=kw["track_payload"])
        if kw.get("user_id") == "owner-a":  # owner feedback is not a customer send
            return {"ok": True}
        msg = build_outbound_message(**kw, reply_markup=None, callback_query_id=None,
            track_event_type=None, priority="normal", critical=True)
        result = _NativeProviderQueueAdapter(channel, service_factory=Service).send(msg)
        return {"ok": result.ok, "meta": {**result.detail, "mode": result.mode, "delivery_key": msg.delivery_key}}

    effects = SimpleNamespace(track_event=track_event, send_message=send_message)
    track_event(event_type="sales_pipeline@v1", payload={
        **scope, "step": "lead_inbound", "lead_id": "native", "name": "Test",
        "source": channel, "customer_id": "123", "conversation_ref": route, "provider_account_id": "77",
    })
    base = {**scope, "user_id": "owner-a", "op": "crm_followup", "channel": "web"}
    def execute(lead, text):
        payload = {**base, "arg": json.dumps({"lead_id": lead, "text": text})}
        decision = SimpleNamespace(decision_id=f"crm-request-{now}", correlation_id=f"crm-request-{now}",
                                   action="sales_pipeline@v1", payload=payload)
        result = handle_sales_pipeline(payload, effects, SimpleNamespace(decision=decision),
            event_store=events, now_ms=now, lead_idempotency_path=str(tmp_path / "claims.jsonl"))
        return result, decision

    if origin == "crm":
        assert not execute("canonical-lead", "Wrong or unverified")[0]["ok"]
        result, archived = execute("verified", "Approved test follow-up")
        assert result["ok"] and result["reason"] == "approval_requested", result
        approval_id = result["approval_id"]
        assert store.get(approval_id).request.metadata["approval_completion_context"]["sales_followup"]["crm_lead_id"] == "verified"
        assert not execute("verified", "A competing message")[0]["ok"]
    else:
        def owner_op(op, arg, at):
            payload = {**base, "op": op, "arg": arg}
            decision = SimpleNamespace(decision_id=f"scheduled-{op}-{at}", correlation_id=f"scheduled-{op}-{at}",
                                       action="sales_pipeline@v1", payload=payload)
            result = handle_sales_pipeline(payload, effects, SimpleNamespace(decision=decision),
                event_store=events, now_ms=at, lead_idempotency_path=str(tmp_path / "claims.jsonl"))
            return result, decision

        owner_op("followup_plan", "1 | 1 | Approved test follow-up", now - 7_200_000)
        _, archived = owner_op("followup_dispatch", "", now)
        approval, = store.list_open(tenant_id=scope["tenant_id"])
        approval_id = approval.request.approval_id
        completion = approval.request.metadata.get("approval_completion_context", {}).get("sales_followup")
        assert completion and completion["lead_id"] == "native" and not completion.get("crm_lead_id")
    assert sent == enqueued == []
    if cancel == "owner_rejected":
        from governance.approval_contract import ApprovalStatus
        monkeypatch.setattr("governance.approval_store.build_default_approval_store", lambda: store)
        old_id = approval_id
        rejected = workflow.evaluate(ApprovalDecision(approval_id=old_id, tenant_id=scope["tenant_id"],
            actor_id="owner-reviewer", role_id=RoleId.OWNER, outcome=ApprovalOutcome.REJECT, rationale="not this message"))
        assert rejected.status is ApprovalStatus.REJECTED
        old_handler = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=events,
            decision_loader=lambda **_: SimpleNamespace(decision=archived), approval_store_factory=lambda: store)
        with pytest.raises(RuntimeError, match="provider_approval_not_approved"):
            old_handler.resume_approved_message(tenant_id=scope["tenant_id"], approval_id=old_id)
        assert sent == enqueued == []
        now += 60_000
        # A new owner intent, never an automatic retry of the rejected one.
        if origin == "crm":
            result, archived = execute("verified", "New explicit follow-up")
            assert result["ok"] and result["approval_id"] != old_id, result
            approval_id = result["approval_id"]
        else:
            owner_op("followup_dispatch", "", now)
            _, _ = owner_op("followup_plan", "1 | 1 | New explicit follow-up", now)
            now += 3_600_001
            _, archived = owner_op("followup_dispatch", "", now)
            fresh, = store.list_open(tenant_id=scope["tenant_id"])
            approval_id = fresh.request.approval_id
            assert approval_id != old_id
        assert sent == enqueued == []
        assert store.get(old_id).status is ApprovalStatus.REJECTED
        declined = [e["payload"] for e in events if e.get("event_type") == "sales_pipeline@v1" and e["payload"].get("step") == "followup_declined"]
        assert len(declined) == 1 and declined[0]["approval_id"] == old_id
        cancel = None
        expected_text = "New explicit follow-up"
    else:
        expected_text = "Approved test follow-up"
    workflow.evaluate(ApprovalDecision(approval_id=approval_id, tenant_id=scope["tenant_id"],
        actor_id="owner-reviewer", role_id=RoleId.OWNER, outcome=ApprovalOutcome.APPROVE, rationale="verified"))
    handler = ProviderAdminRouteHandlers(service_factory=lambda **_: Service(), customer_event_store=events,
        decision_loader=lambda **_: SimpleNamespace(decision=archived), approval_store_factory=lambda: store)
    if origin == "scheduled":
        # Old Telegram approvals lacking a follow-up binding cannot be
        # replayed as a generic, unguarded provider send.
        from dataclasses import replace
        approved = store.get(approval_id)
        metadata = {k: v for k, v in approved.request.metadata.items() if k != "approval_completion_context"}
        unbound = replace(approved, request=replace(approved.request, metadata=metadata))
        store.save(unbound, expected=approved)
        with pytest.raises(RuntimeError, match="sales_followup_approval_context_missing"):
            handler.resume_approved_message(tenant_id=scope["tenant_id"], approval_id=approval_id)
        assert not enqueued and not sent
        store.save(approved, expected=unbound)
    handler.resume_approved_message(tenant_id=scope["tenant_id"], approval_id=approval_id)
    assert len(enqueued) == 1 and not sent
    if cancel == "incoming":
        inbound("new-reply")
        if origin == "scheduled":
            track_event(event_type="sales_pipeline@v1", payload={
                **scope, "step": "lead_inbound", "lead_id": "native", "name": "Test",
                "source": channel, "customer_id": "123", "conversation_ref": route, "provider_account_id": "77",
                "dedupe_key": "new-reply",
            })
    elif cancel == "alias_incoming":
        track_event(event_type="sales_pipeline@v1", payload={
            **scope, "step": "lead_inbound", "lead_id": "native-alias", "name": "Same verified dialog",
            "source": channel, "customer_id": "123", "conversation_ref": route, "provider_account_id": "77",
            "dedupe_key": "new-verified-alias-reply",
        })
    elif cancel == "optout":
        if origin == "crm":
            ctx["leads"].update(**scope, lead_id="verified", status="do_not_contact", idempotency_key="no-contact")
        else:
            owner_op("optout", "1 | подтвердить", now)
    worker = ProviderQueueExecutionRuntime(**queue_args, store=SqliteJobStore(sqlite))
    worker.tick(provider_registry=provider_map(), tenant_id=scope["tenant_id"], job_id=enqueued[0])
    worker.tick(provider_registry=provider_map(), tenant_id=scope["tenant_id"], job_id=enqueued[0])
    assert len(sent) == (0 if cancel else 1)
    if not cancel:
        assert sent[0]["payload"]["peer_id" if channel == "vk" else "chat_id"] == route
        assert (sent[0]["payload"].get("message") or sent[0]["payload"].get("text")) == expected_text
    if origin == "scheduled":
        owner_op("followup_dispatch", "", now)
        from application.business_flows import sales as sales_projection
        from application.business_flows.projection import flow_payloads
        lead = sales_projection.replay(flow_payloads(events, **scope, event_type="sales_pipeline@v1")).leads["native"]
        if not cancel:
            assert not lead.followup_id and not lead.followup_pending_id
            assert len([e for e in events if e.get("event_type") == "sales_pipeline@v1"
                        and e["payload"].get("step") == "followup_settled"
                        and e["payload"].get("delivery_ref") == "external-test-id"]) == 1
        else:
            assert not lead.followup_id
        assert len(sent) == (0 if cancel else 1)


def test_qualification_http_uses_timed_durable_psp_proof_and_scope(tmp_path, monkeypatch):
    import time

    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
    from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
    from billing.payment_provider_contract import PaymentCheckoutSession
    from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    now, day = int(time.time() * 1000), 86_400_000
    events = SqliteEventStore(str(tmp_path / "qualification.sqlite"))
    proofs, provider_calls = {}, []
    def create(request):
        ref = request.metadata["order_id"]
        provider_calls.append(("checkout", ref))
        return PaymentCheckoutSession(tenant_id=request.tenant_id, provider_name="sandbox", external_reference=ref,
            checkout_url="https://sandbox.example/checkout", status="pending", amount_minor=request.amount_minor,
            currency=request.currency)
    def lookup(**kwargs):
        ref = kwargs["external_reference"]
        provider_calls.append(("lookup", ref))
        return proofs[ref]

    with events, monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: (now-75*day)/1000)
        ctx = _build(events)
        scope = ctx["scope"]
        checkout = CommercialCheckoutCoordinator(purchase_service=ctx["purchase"],
            payment_adapter=SimpleNamespace(create_checkout=create), event_store=events, idempotency_store=ctx["claims"])
        settlement = CommercialSettlementReconciler(purchases=ctx["purchase"], checkouts=checkout,
            payment_verifier=SimpleNamespace(fetch_settlement_evidence=lookup), configured_merchant_id="merchant")
        def make_lead(index):
            customer = ctx["customers"].ensure_customer_identity(**scope, channel="telegram", external_subject=f"contact-{index}").customer
            conversation = ctx["conversations"].ensure_ingress(**scope, customer_id=customer.customer_id,
                channel="telegram", route_ref=f"chat:{index}", contact_id=f"message:{index}")
            return ctx["leads"].create(**scope, lead_id=f"lead-{index}", idempotency_key=f"create-{index}",
                customer_id=customer.customer_id, conversation_id=conversation.conversation_id, channel="telegram", status="new")
        older = [ctx["lead"]] + [make_lead(i) for i in range(1, 20)]
        clock.setattr(time, "time", lambda: (now-45*day)/1000)
        recent = [make_lead(i) for i in range(20, 30)]
        # CRM's manual won label is not PSP proof.
        ctx["leads"].update(**scope, lead_id=recent[2].lead_id, status="won", idempotency_key="manual-won")
        def purchase(lead, key, age, verified=True):
            clock.setattr(time, "time", lambda: (now-age*day)/1000)
            order = ctx["purchase"].prepare_purchase(**scope, lead_id=lead.lead_id, customer_id=lead.customer_id,
                program_id=ctx["published"]["id"], offer_id="verified", idempotency_key=key)
            if verified:
                saved = checkout.open_checkout(**scope, order_id=order.order_id)
                proofs[saved.external_reference] = ProviderSettlementEvidence(provider_name="sandbox", merchant_id="merchant",
                    external_reference=saved.external_reference, order_id=order.order_id, invoice_id=order.invoice_id,
                    **scope, currency=order.currency, amount_minor=order.amount_minor, status="succeeded", evidence_id="proof-"+key)
                assert settlement.reconcile(**scope, order_id=order.order_id).provider_verified
                assert ctx["invoices"].verified_commercial_payment_proof(**scope, invoice_id=order.invoice_id,
                    provider_name="sandbox", external_reference=saved.external_reference) == ("proof-"+key, now-age*day)
            else:
                ctx["invoices"].record_payment(**scope, invoice_id=order.invoice_id, amount_minor=order.amount_minor, idempotency_key="manual-"+key)
            return order
        purchase(older[0], "older-first", 65)
        purchase(older[0], "older-repeat", 60)
        purchase(older[1], "older-late", 40)
        purchase(recent[0], "recent-first", 25)
        # A fresh lead doesn't belong to the historical evaluation.
        clock.setattr(time, "time", lambda: (now-2*day)/1000)
        make_lead(30)

    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="qualification-owner"))
    _, owner = policy.issue_owner_session(**scope, subject="owner")
    _, alien = policy.issue_owner_session(tenant_id=scope["tenant_id"], business_id="foreign", subject="foreign")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    router, app = APIRouter(), FastAPI()
    reader = CommercialJourneyContextReader(leads=ctx["leads"], customers=ctx["customers"], conversations=ctx["conversations"],
        messages=ctx["messages"], programs=ctx["programs"], orders=ctx["orders"], invoices=ctx["invoices"], checkouts=checkout)
    register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=ctx["purchase"],
        checkout=checkout, context_reader=reader)
    app.include_router(router)
    http = TestClient(app, base_url="https://testserver")
    base, headers = "/business-workspace/commercial", {"X-API-Key": owner}
    with events:  # reopen the exact SQLite store: proof must survive process-local caches
        before = list(provider_calls), events.latest_append_seq(tenant_id=scope["tenant_id"])
        res = http.get(base + "/funnel-metrics", headers=headers)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["externally_verified_order_count"] == 4
        assert data["buyer_qualification"]["channels"] == [{"channel": "telegram", "older_leads": 20,
            "older_captures": 1, "recent_leads": 10, "recent_captures": 1, "unverified_money_leads": 0,
            "historical_capture_rate": 0.1}]
        from core.actions.catalog import build_schema_registry
        from runtime.handlers.experiments_build import handle_create_experiment
        from runtime.platform.event_store.memory_event_store import MemoryEventStore
        [proposal] = data["buyer_qualification"]["experiment_proposals"]
        assert proposal["status"] == "blocked_before_execution"
        assert proposal["action_type"] == "create_experiment@v1"
        assert proposal["blocking_reasons"] == ["measurement_assignment_unverified", "owner_decision_authority_required"]
        payload = proposal["payload"]
        assert all(payload[k] == scope[k] for k in ("tenant_id", "business_id"))
        assert payload["audience_key"] == "telegram"
        assert payload["primary_metric"] == data["buyer_qualification"]["basis"]
        assert payload["minimum_sample_size"] == 100 and payload["duration_days"] == 60
        assert build_schema_registry().validate(proposal["action_type"], payload, version=1) == 1
        assert http.get(base + "/funnel-metrics", headers=headers).json()["buyer_qualification"]["experiment_proposals"] == [proposal]
        # Contract proof in a separate in-memory store only: the signed owner read has no execution authority.
        isolated = MemoryEventStore()
        verified = handle_create_experiment(payload, None, SimpleNamespace(decision=SimpleNamespace(
            action=proposal["action_type"], decision_id="test-only", correlation_id="test-only",
            issuer_id="test-only", contract_v2={"business_id": scope["business_id"]})), event_store=isolated)
        assert verified["status"] == "verified" and verified["experiment_id"] == payload["experiment_id"]
        foreign = http.get(base + "/funnel-metrics", headers={"X-API-Key": alien}).json()["buyer_qualification"]
        assert foreign["channels"] == foreign["experiment_proposals"] == []
        assert http.get(base + "/funnel-metrics").status_code == 401
        path = base + f"/leads/{recent[2].lead_id}"
        context = http.get(path + "/context", headers=headers).json()
        advisory = http.get(path + "/funnel-advisory", headers=headers).json()
        assert context["sales_stage"] == "won" and advisory["derived_stage"] != "won"
        assert context["context_fingerprint"] == advisory["context_fingerprint"]
        assert http.get(path + "/funnel-advisory", headers={"X-API-Key": alien}).status_code == 404
        assert before == (provider_calls, events.latest_append_seq(tenant_id=scope["tenant_id"]))
        with monkeypatch.context() as clock:
            clock.setattr(time, "time", lambda: (now-20*day)/1000)
            manual = ctx["purchase"].prepare_purchase(**scope, lead_id=recent[1].lead_id, customer_id=recent[1].customer_id,
                program_id=ctx["published"]["id"], offer_id="verified", idempotency_key="manual-order")
            ctx["invoices"].record_payment(**scope, invoice_id=manual.invoice_id, amount_minor=manual.amount_minor, idempotency_key="manual-paid")
        uncertain_result = http.get(base + "/funnel-metrics", headers=headers).json()["buyer_qualification"]
        assert uncertain_result["experiment_proposals"] == []
        uncertain = uncertain_result["channels"][0]
        assert uncertain["recent_captures"] == 1 and uncertain["unverified_money_leads"] == 1
        assert uncertain["historical_capture_rate"] is None


def test_origin_does_not_infer_old_or_later_interaction_and_rechecks_canonical_binding(monkeypatch):
    import time
    from dataclasses import replace

    legacy = _build()
    def proof(ctx):
        return ctx["context"].inquiry_origin(**ctx["scope"], lead_id=ctx["lead"].lead_id,
            customer_id=ctx["customer"].customer_id, order_created_at_ms=time.time_ns() // 1_000_000 + 100)
    assert proof(legacy)["status"] == "legacy_origin_unbound"
    assert proof(legacy)["interaction_id"] is None
    ctx = _build(verified_ingress=True)
    scope, lead = ctx["scope"], ctx["lead"]
    later = ctx["messages"].record(identity=MessageIdentity(message_id="later", **scope, channel=lead.channel,
        direction=MessageDirection.INBOUND), customer_id=lead.customer_id, conversation_id=lead.conversation_id)
    exact = proof(ctx)
    assert exact["interaction_id"] == ctx["first"].message_id != later.message_id
    with monkeypatch.context() as forged:
        forged.setattr(ctx["messages"], "get", lambda **_: replace(ctx["first"], direction=MessageDirection.OUTBOUND))
        assert proof(ctx)["status"] == "identity_conflict"
        assert proof(ctx)["interaction_id"] is None
    with monkeypatch.context() as forged:
        forged.setattr(ctx["messages"], "get", lambda **_: replace(ctx["first"], business_id="unrelated"))
        assert proof(ctx)["status"] == "identity_conflict"
    ctx["messages"].archive(**scope, message_id=ctx["first"].message_id, idempotency_key="origin-archived")
    assert proof(ctx)["status"] == "message_unavailable"
    assert proof(ctx)["interaction_id"] is None
