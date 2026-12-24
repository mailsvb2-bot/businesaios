"""Authenticated commercial owner HTTP: scopes, money truth, checkout fail-closed."""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
from adapters.api.fastapi.business_workspace_commercial_routes import register_business_workspace_commercial_routes
from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from application.organization import OrganizationRegistry
from application.partner import PartnerRegistry
from billing.invoice_registry import InvoiceRegistry
from contracts.customer import Customer, CustomerRecord
from contracts.partner import PartnerPartyKind
from core.offers.offer_types import OfferSummary
from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore


class Customers:
    def get_customer(self, *, tenant_id, business_id, customer_id):
        if customer_id != "customer-a":
            raise LookupError("customer_not_found")
        return CustomerRecord(customer=Customer(
            tenant_id=tenant_id, business_id=business_id, customer_id=customer_id,
        ))


class Offers:
    def resolve(self, *, key):
        return SimpleNamespace(id="catalog@v1", list_offers=lambda: [OfferSummary(
            offer_id="approved", title="Real course", base_price_rub=500,
            meta={"program_id": key.product_id, "business_id": key.business_id},
        )])


def test_owner_scoped_order_payment_visibility_and_psp_guard(tmp_path):
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="commercial-test")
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
    events, idem = MemoryEventStore(), InMemoryIdempotencyStore()
    scope = {"tenant_id": "tenant-a", "business_id": "business-a"}
    leads = LeadRegistry(event_store=events, idempotency_store=idem)
    leads.create(**scope, lead_id="lead-a", idempotency_key="lead-a",
                 customer_id="customer-a", conversation_id="conversation-a", channel="telegram")
    programs = ProgramPublicationRegistry(event_store=events, idempotency_store=idem)
    published = programs.publish(
        access_mode="paid",
        **scope, actor_id="owner-a", title="Existing course", idempotency_key="course",
        lessons=[{"title": "Lesson", "content_kind": "text", "content_ref": "Text"}],
    )
    purchasing = CommercialProgramPurchaseService(
        leads=leads, customers=Customers(), programs=programs, offers=Offers(),
        orders=OrderStore(event_store=events),
        invoices=InvoiceRegistry(event_store=events, idempotency_store=idem),
    )
    organizations = OrganizationRegistry(event_store=events, idempotency_store=idem)
    organizations.create(
        **scope, organization_id="org-partner-a", idempotency_key="org-partner",
        occurred_at_ms=1,
    )
    partner_registry = PartnerRegistry(event_store=events, idempotency_store=idem)
    partner_registry.create(
        **scope, partner_id="partner-a", party_kind=PartnerPartyKind.ORGANIZATION,
        party_id="org-partner-a", idempotency_key="partner-a", occurred_at_ms=2,
    )
    router = APIRouter()
    def preview_engagement(**values):
        assert values["tenant_id"] == "tenant-a"
        assert values["business_id"] in {"business-a", "business-b"}
        return {"business_id": values["business_id"],
                "followup_queued": False, "message_sent": False,
                "expected_fingerprint": values["expected_fingerprint"]}

    register_business_workspace_commercial_routes(router=router, auth_bundle=auth,
                                                   purchases=purchasing,
                                                   partner_registry=partner_registry,
                                                   context_reader=SimpleNamespace(
                                                       evaluate_sales_engagement=preview_engagement,
                                                   ))
    app = FastAPI()
    app.include_router(router)
    base = "/business-workspace/commercial"
    body = {"lead_id": "lead-a", "customer_id": "customer-a",
            "program_id": published["id"], "offer_id": "approved",
            "idempotency_key": "buy-one"}
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post(base + "/orders", json=body).status_code == 401
        assert client.post(base + "/orders", headers={"X-API-Key": alien},
                           json=body).status_code == 404
        owner_headers = {"X-API-Key": owner}
        engage_path = base + "/leads/lead-a/engagement-review"
        review_body = {"expected_fingerprint": "fingerprint-one",
                       "model_confidence": 0.9, "customer_opted_out": True}
        assert client.post(engage_path, json=review_body).status_code == 401
        reviewed = client.post(engage_path, json=review_body, headers=owner_headers)
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["business_id"] == "business-a"
        assert reviewed.json()["message_sent"] is False
        assert reviewed.json()["followup_queued"] is False
        another = client.post(engage_path, json=review_body,
                              headers={"X-API-Key": alien})
        assert another.status_code == 200
        assert another.json()["business_id"] == "business-b"
        assert client.post(engage_path, json={
            **review_body, "execute_now": True,
        }, headers=owner_headers).status_code == 422
        candidates = [{
            "partner_id": "partner-a", "name": "Health magazine",
            "topics": ["psychology", "health"], "followers": 8000,
            "contact_basis": "public_business_contact",
            "contact_value": "media@example.org", "source_url": "https://example.org",
        }]
        rank_body = {"audience_terms": ["psychology"], "candidates": candidates}
        rank = client.post(base + "/partner-opportunities/rank",
                           headers=owner_headers, json=rank_body)
        assert rank.status_code == 200, rank.text
        assert rank.json()["outbound_sent"] is False
        assert rank.json()["advisory_only"] is True
        assert rank.json()["ranking"][0]["eligible_for_automatic_contact"] is False
        prepared = client.post(
            base + "/partner-opportunities/prepare", headers=owner_headers,
            json={
                "candidate": candidates[0], "business_name": "Practice",
                "offering": "Workshop", "campaign_topic": "Psychology",
                "target_url": "https://example.org/workshop",
            },
        )
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()["outbound_sent"] is False
        assert prepared.json()["proposal"]["requires_human_approval"] is True
        assert "Psychology" in prepared.json()["proposal"]["outreach_draft"]
        assert client.post(
            base + "/partner-opportunities/prepare",
            headers={"X-API-Key": alien},
            json={
                "candidate": candidates[0], "business_name": "Practice",
                "offering": "Workshop", "campaign_topic": "Psychology",
                "target_url": "https://example.org/workshop",
            },
        ).status_code == 404
        assert client.post(
            base + "/partner-opportunities/prepare", headers=owner_headers,
            json={
                "candidate": candidates[0], "business_name": "Practice",
                "offering": "Workshop", "campaign_topic": "Psychology",
                "target_url": "http://example.org/unsafe",
            },
        ).status_code == 422
        alien_rank = client.post(base + "/partner-opportunities/rank",
                                 headers={"X-API-Key": alien}, json=rank_body)
        assert alien_rank.status_code == 404
        assert client.post(base + "/partner-opportunities/rank", json=rank_body).status_code == 401
        assert client.post(
            base + "/partner-opportunities/rank", headers=owner_headers,
            json={"audience_terms": ["psychology"], "candidates": [
                {**candidates[0], "business_id": "business-b"},
            ]},
        ).status_code == 422
        before_metrics = client.get(base + "/funnel-metrics", headers=owner_headers)
        assert before_metrics.status_code == 200
        assert before_metrics.json()["lead_count"] == 1
        assert before_metrics.json()["order_count"] == 0
        assert before_metrics.json()["current_eligible_minor_by_currency"] == {}
        assert before_metrics.json()["priority_review_stages"] == []
        leads.record_work(**scope, lead_id="lead-a", actor_id="owner-a", idempotency_key="past-contact", next_contact_at_ms=1)
        overdue = client.get(base + "/funnel-metrics", headers=owner_headers).json()
        assert overdue["overdue_followup_by_stage"] == {"new": 1}
        assert overdue["priority_review_stages"] == ["new"]
        assert before_metrics.json()["verified_gross_captured_minor_by_currency"] == {}
        foreign_metrics = client.get(base + "/funnel-metrics", headers={"X-API-Key": alien})
        assert foreign_metrics.status_code == 200
        assert foreign_metrics.json()["lead_count"] == 0
        assert foreign_metrics.json()["order_count"] == 0
        assert foreign_metrics.json()["priority_review_stages"] == []
        assert client.get(base + "/funnel-metrics").status_code == 401
        leads_response = client.get(base + "/leads", headers=owner_headers)
        assert leads_response.status_code == 200
        assert leads_response.json()["leads"][0]["customer_id"] == "customer-a"
        assert client.get(base + "/leads", headers={"X-API-Key": alien}).json() == {"leads": []}
        quote = client.get(base + "/offers/" + published["id"], headers=owner_headers)
        assert quote.status_code == 200 and quote.json()["offers"][0]["amount_minor"] == 50000
        made = client.post(base + "/orders", headers=owner_headers, json=body)
        assert made.status_code == 200, made.text
        order = made.json()
        assert order["amount_minor"] == 50000 and order["invoice_status"] == "issued"
        assert client.post(base + "/orders", headers=owner_headers, json=body).json() == order
        detail = client.get(base + "/orders/" + order["order_id"], headers=owner_headers)
        assert detail.status_code == 200
        assert detail.json()["invoice_status"] == "issued"
        assert detail.json()["provider_verified"] is False
        assert client.get(base + "/orders/" + order["order_id"] + "/attribution", headers=owner_headers).status_code == 503
        assert client.get(base + "/orders/" + order["order_id"],
                          headers={"X-API-Key": alien}).status_code == 404
        assert client.get(base + "/orders", headers={"X-API-Key": alien}).json() == {"orders": []}
        assert len(client.get(base + "/orders", headers=owner_headers).json()["orders"]) == 1
        metrics = client.get(base + "/funnel-metrics", headers=owner_headers).json()
        assert metrics["order_count"] == 1
        assert metrics["externally_verified_order_count"] == 0
        assert metrics["verified_gross_captured_minor_by_currency"] == {}
        assert metrics["external_payment_proof_required"] is True
        assert metrics["order_review_by_blocker"] == {"payment_pending": {
            "order_ids": [order["order_id"]], "verified_minor_by_currency": {}}}

        denied = client.post(base + "/orders/" + order["order_id"] + "/checkout",
                             headers=owner_headers)
        assert denied.status_code == 503
        assert denied.json()["detail"] == "commercial_psp_unconfigured"
        assert client.post(base + "/orders", headers=owner_headers,
                           json={**body, "amount_minor": 1}).status_code == 422


def test_ad_spend_refresh_persists_failed_read_and_success_before_ack_then_reads_scoped_owner_http(tmp_path, monkeypatch):
    from datetime import timedelta
    from uuid import uuid4

    from application.business_flows import ad_spend_guard as sg
    from runtime.execution.context import current_execution_business_id, execution_business_scope
    from runtime.handler_impl.domains.business_flow_ops import handle_event_series
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.unit.business_flows.test_ad_spend_guard import NOW
    from tests.unit.business_flows.test_ad_spend_guard import auth as make_auth

    monkeypatch.setenv(sg.REPORT_TZ_ENV, "Europe/Moscow")
    monkeypatch.setenv("BAI_CONFIRMED_AD_SPEND_ENABLED", "1")
    policy = ApiKeyPolicy(store=PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="spend-owner"))
    _, owner = policy.issue_owner_session(tenant_id="t", business_id="b", subject="owner")
    _, alien = policy.issue_owner_session(tenant_id="t", business_id="foreign", subject="other")
    auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
        security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
    path = str(tmp_path / "spend.sqlite")
    a = make_auth()
    prepared = {"step": "ad_spend_prepared", "business_id": "b", "authorization_id": "a1",
        "snapshot": sg._snap_dict(a.consent), "currency": a.currency,
        "hard_cap_minor": a.hard_cap_minor, "daily_cap_minor": a.daily_cap_minor, "expires_at": a.expires_at.isoformat()}
    with SqliteEventStore(path) as events:
        for fact in [prepared, {"step": "ad_spend_launched", "business_id": "b", "authorization_id": "a1"}]:
            events.append_event({"tenant_id": "t", "user_id": "owner", "event_type": "event_series@v1", "payload": fact})
        def track_event(**kw):
            events.append_event({"tenant_id": "t", **kw})
            return {"ok": True}
        def refresh(amount, at):
            decision = SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex)
            def provider(**kw):
                assert kw["action"] == "read_budget" and kw["tenant_id"] == "t" and current_execution_business_id() == "b"
                result = {"external_account_id": "acc", "external_campaign_id": "cmp", "currency": "RUB",
                          "strategy": "manual", "report_date": "2026-10-23", "available_budget_minor": 500}
                if amount is not None:
                    result["spent_today_minor"] = amount
                return {"ok": True, "status": "done", "result": result}
            fx = SimpleNamespace(ad_provider_action=provider, track_event=track_event,
                send_message=lambda **kw: {"ok": False, "reason": "owner_ack_lost"})
            with execution_business_scope("b"):
                handle_event_series({"tenant_id": "t", "user_id": "owner", "business_id": "b", "channel": "web",
                    "op": "spend_sync"}, fx, SimpleNamespace(decision=decision), event_store=events, now_ms=int(at.timestamp()*1000))
        refresh(123, NOW)
        refresh(None, NOW+timedelta(minutes=1))
    with SqliteEventStore(path) as events:
        router, app = APIRouter(), FastAPI()
        register_business_workspace_commercial_routes(router=router, auth_bundle=auth, purchases=None, event_store=events)
        app.include_router(router)
        url = "/business-workspace/commercial/ad-spend/confirmed"
        with TestClient(app, base_url="https://testserver") as client:
            assert client.get(url).status_code == 401
            result = client.get(url, headers={"X-API-Key": owner})
            assert result.status_code == 200
            assert result.json()["status"] == "incomplete" and result.json()["totals_minor"] == {"RUB": 123}
            assert result.json()["unavailable_campaign_days"] == 1
            assert client.get(url, headers={"X-API-Key": alien}).json()["status"] == "no_confirmed_source"
