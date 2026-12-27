"""Read-only ACG conversion candidate from the actual canonical paid journey."""
from __future__ import annotations

import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from adapters.api.fastapi.business_workspace_program_routes import register_business_workspace_program_routes
from application.commerce.phase18_commercial_access import CanonicalPaidProgramAccess, _conversion_export_projection
from application.commerce.phase18_commercial_checkout import CommercialCheckoutCoordinator
from application.commerce.phase18_commercial_context import CommercialJourneyContextReader
from application.organization.registry import OrganizationRegistry
from billing.payment_provider_contract import PaymentCheckoutSession
from billing.phase18_commercial_settlement import CommercialSettlementReconciler, ProviderSettlementEvidence
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from interfaces.ads.registry import CONNECTORS
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from tests.integration.api.test_phase18_commercial_context_journey import _build
from tests.support.owner_access import owner_access


def conversion_fixture(events, tmp_path):
    scope = {"tenant_id": "conversion-" + uuid4().hex, "business_id": "business"}
    ctx = _build(events, verified_ingress=True, scope=scope)
    customer, lead, program = ctx["customer"].customer_id, ctx["lead"].lead_id, ctx["published"]["id"]
    order = ctx["purchase"].prepare_purchase(**scope, lead_id=lead, customer_id=customer,
        program_id=program, offer_id="verified", idempotency_key="conversion-order")
    calls = {"checkout": 0, "capture": 0}

    def create(request):
        calls["checkout"] += 1
        return PaymentCheckoutSession(tenant_id=request.tenant_id, provider_name="sandbox", external_reference="conversion-ref",
            checkout_url="https://sandbox.example/pay", status="pending", amount_minor=request.amount_minor, currency=request.currency)

    checkout = CommercialCheckoutCoordinator(purchase_service=ctx["purchase"], payment_adapter=SimpleNamespace(create_checkout=create),
        event_store=events, idempotency_store=ctx["claims"])
    proof = ProviderSettlementEvidence(provider_name="sandbox", merchant_id="merchant", external_reference="conversion-ref",
        order_id=order.order_id, invoice_id=order.invoice_id, **scope, currency=order.currency, amount_minor=order.amount_minor,
        status="succeeded", evidence_id="conversion-capture")

    def verify(**_):
        calls["capture"] += 1
        return proof

    settlement = CommercialSettlementReconciler(purchases=ctx["purchase"], checkouts=checkout,
        payment_verifier=SimpleNamespace(fetch_settlement_evidence=verify), configured_merchant_id="merchant")
    reversal = {"reversed": False, "available": True}

    def reversal_reader(**kw):
        assert kw == {**scope, "order_id": order.order_id, "invoice_id": order.invoice_id}
        if not reversal["available"]:
            raise RuntimeError("reversal_unavailable")
        return reversal["reversed"]

    access = CanonicalPaidProgramAccess(purchases=ctx["purchase"], checkouts=checkout, reversal_reader=reversal_reader)
    ctx["programs"].bind_paid_access_authority(access)
    context = CommercialJourneyContextReader(leads=ctx["leads"], customers=ctx["customers"], conversations=ctx["conversations"],
        messages=ctx["messages"], programs=ctx["programs"], orders=ctx["orders"], invoices=ctx["invoices"], checkouts=checkout, paid_access=access)
    org = OrganizationRegistry(event_store=events, idempotency_store=ctx["claims"])
    for business, actor in ((scope["business_id"], "owner"), ("other-business", "other-owner")):
        org.create(tenant_id=scope["tenant_id"], business_id=business, organization_id=business, name=business, idempotency_key="org-"+business)
        owner_access(events, scope["tenant_id"], business, True, actor=actor)
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="conversion-test-only"))
    _, owner = policy.issue_owner_session(**scope, subject="owner")
    _, other = policy.issue_owner_session(tenant_id=scope["tenant_id"], business_id="other-business", subject="other-owner")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    router = APIRouter()
    register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=ctx["purchase"], checkout=checkout,
        paid_access=access, settlement=settlement, context_reader=context, event_store=events)
    register_business_workspace_program_routes(router=router, auth_bundle=auth, programs=ctx["programs"])
    app = FastAPI()
    app.include_router(router)
    url = "/business-workspace/commercial/orders/" + order.order_id + "/attribution"

    def capture():
        checkout.open_checkout(**scope, order_id=order.order_id)
        assert settlement.reconcile(**scope, order_id=order.order_id).provider_verified

    def complete():
        enrollment = ctx["programs"].enroll_customer(**scope, actor_id="owner", program_id=program, customer_id=customer)
        lesson = dict(**scope, program_id=program, enrollment_id=enrollment["id"], lesson_position=1)
        stamp = enrollment["enrolled_at_ms"] + 1
        ctx["programs"].record_provider_acceptance(**lesson, provider_key="telegram", approval_id="approval-1", decision_id="send-decision",
            provider_message_id="provider-message", history_id="history-1", recorded_at_ms=stamp)
        completion = dict(**lesson, attested_by="owner", decision_id="completion-decision", recorded_at_ms=stamp+1)
        assert ctx["programs"].record_lesson_completion(**completion) == ctx["programs"].record_lesson_completion(**completion)

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_actual_owner_conversion_candidate_is_read_only_replay_safe_and_revoked(tmp_path, backend, monkeypatch):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory = nullcontext(MemoryEventStore()) if backend == "memory" else PostgresEventStore(dsn, enabled=True)
    with factory as events:
        f = conversion_fixture(events, tmp_path)
        headers, alien = {"X-API-Key": f.owner}, {"X-API-Key": f.other}
        unavailable_router = APIRouter()
        register_business_workspace_commercial_routes(router=unavailable_router, auth_bundle=f.auth, purchases=f.ctx["purchase"],
            paid_access=f.access, checkout=f.checkout, context_reader=f.context)
        unavailable = FastAPI()
        unavailable.include_router(unavailable_router)
        with TestClient(unavailable, base_url="https://testserver") as http:
            assert http.get(f.url, headers=headers).status_code == 503
        with TestClient(f.app, base_url="https://testserver") as http:
            def read():
                response = http.get(f.url, headers=headers)
                assert response.status_code == 200, response.text
                return response.json()["payload"]["conversion_export"]
            assert http.get(f.url).status_code == 401
            assert http.get(f.url, headers=alien).status_code == 404
            unpaid = read()
            assert unpaid["first_party_candidate"]["status"] == "blocked"
            assert "missing_payment" in unpaid["first_party_candidate"]["blockers"]
            f.capture()
            paid = read()["first_party_candidate"]
            assert paid["blockers"] == ["missing_outcome"] and paid["dedup_key"] is None
            f.complete()
            seq = events.latest_append_seq(tenant_id=f.scope["tenant_id"])
            result = read()
            assert read() == result
            candidate = result["first_party_candidate"]
            assert candidate["status"] == "verified_first_party" and not candidate["blockers"]
            assert len(candidate["dedup_key"]) == len(candidate["evidence_fingerprint"]) == 64
            assert result["status"] == "blocked" and result["sent"] is False
            assert set(result["missing"]) == {"verified_provider_click_identity", "conversion_export_consent", "configured_conversion_export_destination"}
            assert result["consent"] == {"purpose": "advertising_conversion_export", "status": "authority_unavailable"}
            assert result["provider_identity"] == {"status": "unverified"}
            assert result["destination"]["status"] == "transport_contract_unavailable" and not result["destination"]["account_scope_verified"]
            assert {p["provider"]: p["connector_status"] for p in result["destination"]["provider_contracts"]} == {k:v["status"] for k,v in CONNECTORS.items()}
            assert all(p["conversion_export_supported"] is False for p in result["destination"]["provider_contracts"])
            assert events.latest_append_seq(tenant_id=f.scope["tenant_id"]) == seq and f.calls == {"checkout": 1, "capture": 1}
            # Current owner authority is rechecked at both edges of the read.
            owner_access(events, f.scope["tenant_id"], f.scope["business_id"], False, actor="owner")
            assert http.get(f.url, headers=headers).status_code == 403
            owner_access(events, f.scope["tenant_id"], f.scope["business_id"], True, actor="owner")
            origin = f.context.inquiry_origin
            def revoked_during_read(**kw):
                value = origin(**kw)
                owner_access(events, f.scope["tenant_id"], f.scope["business_id"], False, actor="owner")
                return value
            with monkeypatch.context() as m:
                m.setattr(f.context, "inquiry_origin", revoked_during_read)
                assert http.get(f.url, headers=headers).status_code == 403
            owner_access(events, f.scope["tenant_id"], f.scope["business_id"], True, actor="owner")
            with monkeypatch.context() as m:
                m.setattr(f.context, "inquiry_origin", revoked_during_read)
                denied = http.post(f.url.replace("/attribution", "/reconcile"), headers=headers, json={})
                assert denied.status_code == 403 and "first_party_candidate" not in denied.text
            owner_access(events, f.scope["tenant_id"], f.scope["business_id"], True, actor="owner")
            assert read()["first_party_candidate"] == candidate
            f.reversal["reversed"] = True
            reversed_candidate = read()["first_party_candidate"]
            assert reversed_candidate["status"] == "blocked" and reversed_candidate["dedup_key"] is None
            assert reversed_candidate["evidence_fingerprint"] is None and "payment_not_currently_eligible" in reversed_candidate["blockers"]
            f.reversal["available"] = False
            with pytest.raises(RuntimeError, match="reversal_unavailable"):
                http.get(f.url, headers=headers)


def test_conversion_key_is_scope_bound_and_not_a_proof_revision_key():
    payload = {"tenant_id": "tenant", "business_id": "business", "verified": True,
               "chain": {"interaction":"message", "customer":"customer", "conversion":"order", "payment":"proof", "outcome":"receipt"}}
    options = dict(ready=SimpleNamespace(eligible=True), amount_minor=10, currency="RUB", origin={"observed_at_ms": 1})
    baseline = _conversion_export_projection(payload, **options)["first_party_candidate"]
    revised = _conversion_export_projection({**payload, "chain": {**payload["chain"], "payment":"different-proof"}}, **options)["first_party_candidate"]
    assert baseline["dedup_key"] == revised["dedup_key"] and baseline["evidence_fingerprint"] != revised["evidence_fingerprint"]
    foreign = _conversion_export_projection({**payload, "business_id":"different"}, **options)["first_party_candidate"]
    assert baseline["dedup_key"] != foreign["dedup_key"]
    missing = _conversion_export_projection({**payload, "chain": {**payload["chain"], "interaction":""}}, **options)["first_party_candidate"]
    assert missing == {"status":"blocked","kind":"fulfilled_purchase_v1","dedup_key":None,"evidence_fingerprint":None,"blockers":["missing_interaction"]}


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_equal_ms_revocation_never_revives_conversion_owner(tmp_path, backend):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if backend == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    factory = nullcontext(MemoryEventStore()) if backend == "memory" else PostgresEventStore(dsn, enabled=True)
    with factory as events:
        f = conversion_fixture(events, tmp_path)
        f.capture()
        f.complete()
        headers = {"X-API-Key": f.owner}
        with TestClient(f.app, base_url="https://testserver") as http:
            assert http.get(f.url, headers=headers).json()["payload"]["conversion_export"]["first_party_candidate"]["status"] == "verified_first_party"
            # Equal-millisecond role transitions must follow durable append order,
            # not random event-id order. This test makes lexical order opposite.
            stamp = max(int(row.get("timestamp_ms") or 0) for row in events.iter_events(tenant_id=f.scope["tenant_id"], event_type="admin_role_set")) + 1
            for label, enabled in (("z-grant", True), ("a-revoke", False)):
                events.append_event({"event_id": label+f.scope["tenant_id"], "tenant_id": f.scope["tenant_id"],
                    "user_id":"workspace-admin", "event_type":"admin_role_set", "timestamp_ms":stamp,
                    "payload":{**f.scope,"target_user_id":"owner","role":"owner","enabled":enabled}})
            result = http.get(f.url, headers=headers)
            assert result.status_code == 403 and "first_party_candidate" not in result.text
