"""Full canonical lead -> paid program -> merchant settlement -> entitlement proof."""
from __future__ import annotations

from dataclasses import replace

from application.commerce.phase18_commercial_checkout import build_yookassa_commercial_bundle
from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from billing.invoice_registry import InvoiceRegistry
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tests.integration.api.test_phase18_commercial_settlement_journey import Customers, Offers


def test_merchant_read_drives_one_canonical_invoice_and_revokes_access_on_refund():
    scope = dict(tenant_id="tenant-a", business_id="business-a")
    events, claims = MemoryEventStore(), InMemoryIdempotencyStore()
    leads = LeadRegistry(event_store=events, idempotency_store=claims)
    leads.create(**scope, lead_id="lead-a", customer_id="customer-a",
                 conversation_id="conversation-a", channel="telegram",
                 idempotency_key="new-lead", status="new", source="telegram")
    programs = ProgramPublicationRegistry(event_store=events, idempotency_store=claims)
    program = programs.publish(
        **scope, access_mode="paid", actor_id="owner-a", title="Published course",
        lessons=[{"title": "Lesson 1", "content_kind": "text", "content_ref": "First lesson"}],
        idempotency_key="program-1",
    )
    purchases = CommercialProgramPurchaseService(
        leads=leads, customers=Customers(), programs=programs, offers=Offers(),
        orders=OrderStore(event_store=events),
        invoices=InvoiceRegistry(event_store=events, idempotency_store=claims),
    )
    order = purchases.prepare_purchase(
        **scope, lead_id="lead-a", customer_id="customer-a",
        program_id=program["id"], offer_id="course", idempotency_key="buyer-one",
    )
    snapshot = {}
    def create(*, amount_minor, currency, customer_id, description, idempotency_key, metadata):
        assert amount_minor == order.amount_minor and currency == "RUB"
        assert metadata["tenant_id"] == "tenant-a"
        snapshot.update({
            "id": "merchant-payment-1", "status": "pending", "paid": False, "test": False,
            "recipient": {"account_id": "merchant-a"},
            "amount": {"value": "890.00", "currency": "RUB"},
            "confirmation": {"confirmation_url": "https://yookassa.ru/checkout/merchant-1"},
            "metadata": metadata,
        })
        return dict(snapshot)

    def read(payment_id):
        assert payment_id == "merchant-payment-1"
        return dict(snapshot)

    bound = build_yookassa_commercial_bundle(
        purchases=purchases, event_store=events, idempotency_store=claims,
        merchant_id="merchant-a", sealed_create_payment=create, sealed_fetch_payment=read,
    )
    checkout = bound.checkout.open_checkout(**scope, order_id=order.order_id)
    assert checkout.external_reference == "merchant-payment-1"
    assert bound.settlement.reconcile(**scope, order_id=order.order_id).provider_verified is False
    assert bound.paid_access.require_access(
        **scope, customer_id="customer-a", program_id=program["id"],
    ) is False

    snapshot.update(status="succeeded", paid=True, captured_at="2026-10-13T12:00:00Z")
    paid = bound.settlement.reconcile(**scope, order_id=order.order_id)
    assert paid.provider_verified is True
    assert paid.paid_minor == order.amount_minor
    assert bound.settlement.reconcile(**scope, order_id=order.order_id) == paid
    assert bound.paid_access.require_access(
        **scope, customer_id="customer-a", program_id=program["id"],
    ) is True
    snapshot["refunded_amount"] = {"value": "100.00", "currency": "RUB"}
    assert bound.paid_access.require_access(
        **scope, customer_id="customer-a", program_id=program["id"],
    ) is False

    restored = InvoiceRegistry(event_store=events, idempotency_store=claims)
    assert restored.get(**scope, invoice_id=order.invoice_id).paid_minor == 89000
    assert restored.has_verified_psp_payment_evidence(
        **scope, invoice_id=order.invoice_id,
        evidence_id="yookassa:payment:merchant-payment-1",
    ) is True

    # Restart reconstructs the canonical merchant integration from durable
    # event facts. Idempotent checkout and settlement must not mint new money.
    restored_purchases = CommercialProgramPurchaseService(
        leads=LeadRegistry(event_store=events, idempotency_store=claims),
        customers=Customers(),
        programs=ProgramPublicationRegistry(event_store=events, idempotency_store=claims),
        offers=Offers(), orders=purchases.orders,
        invoices=restored,
    )
    restarted = build_yookassa_commercial_bundle(
        purchases=restored_purchases, event_store=events, idempotency_store=claims,
        merchant_id="merchant-a", sealed_create_payment=create, sealed_fetch_payment=read,
    )
    assert restarted.checkout.open_checkout(**scope, order_id=order.order_id) == checkout
    refunded = restarted.settlement.reconcile(**scope, order_id=order.order_id)
    # The immutable capture remains exactly the same; the fresh PSP observation changes.
    assert paid.provider_status == "succeeded"
    assert refunded == replace(paid, provider_status="refunded")
    assert restarted.settlement.reconcile(**scope, order_id=order.order_id) == refunded
    assert len([event for event in events if (event.get("payload") or {}).get("fact_type")
                == "invoice.payment_recorded"]) == 1
    assert restarted.paid_access.require_access(
        **scope, customer_id="customer-a", program_id=program["id"],
    ) is False

    # Reconciliation must not reverse an already-settled invoice when the
    # provider later reports a refund. The durable payment evidence remains,
    # but revoked entitlement must be recomputed on every attempt.
    snapshot["status"] = "canceled"
    assert restarted.settlement.reconcile(
        **scope, order_id=order.order_id,
    ).provider_verified is False
    assert restarted.paid_access.require_access(
        **scope, customer_id="customer-a", program_id=program["id"],
    ) is False


def test_signed_refund_lifetime_readback_requires_complete_exact_durable_provider_records(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest
    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry
    from billing.recovery_contracts import RefundResult
    from billing.refund_orchestrator import _RefundEventSpineProjection
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.integration.api.test_phase18_paid_program_commercial_journey import commercial_app
    from tests.integration.api.test_phase18_stars_dual_commercial_journey import _environment
    from tests.integration.api.test_phase18_webinar_participant_journey import owner_access

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    store = SqliteEventStore(str(tmp_path / "events.sqlite"))
    claims = SQLiteIdempotencyStore(tmp_path / "claims.sqlite")
    calls, snapshot, refunds = [], {}, {}
    def create(**request):
        calls.append("create-fixture")
        snapshot.update(id="payment-1", status="pending", paid=False, test=False, recipient={"account_id": "merchant-a"},
            amount={"value": "890.00", "currency": "RUB"}, metadata=request["metadata"],
            confirmation={"confirmation_url": "https://sandbox.example/fixture"})
        return dict(snapshot)
    def read(payment_id):
        assert payment_id == "payment-1"
        calls.append("payment:" + payment_id)
        return dict(snapshot)
    def read_refund(ref):
        calls.append("read:" + ref)
        return dict(refunds[ref])

    with store:
        scope, _, _, purchases, program = _environment(events=store, claims=claims)
        order = purchases.prepare_purchase(**scope, lead_id="lead-a", customer_id="customer-a", program_id=program["id"],
                                          offer_id="course", idempotency_key="buyer")
        bundle = build_yookassa_commercial_bundle(purchases=purchases, event_store=store,
            idempotency_store=claims, merchant_id="merchant-a", sealed_create_payment=create, sealed_fetch_payment=read,
            sealed_fetch_refund=read_refund)
        bundle.checkout.open_checkout(**scope, order_id=order.order_id)
        snapshot.update(status="succeeded", paid=True, captured_at="2026-10-13T12:00:00Z",
                        test=False, recipient={"account_id": "merchant-a"})
        assert bundle.settlement.reconcile(**scope, order_id=order.order_id).verified_refunded_minor is None
        invoice = purchases.invoices.get(**scope, invoice_id=order.invoice_id)
        purchases.invoices.credit(**scope, invoice_id=order.invoice_id, idempotency_key="credit")
        for business, actor in (("business-a", "owner-a"), ("business-b", "owner-b")):
            OrganizationRegistry(event_store=store, idempotency_store=claims).create(
                tenant_id="tenant-a", business_id=business, organization_id=business,
                name=business, idempotency_key="org-" + business)
            owner_access(store, "tenant-a", business, True, actor=actor)
        e = SimpleNamespace(events=store, purchases=purchases, programs=purchases.programs,
                            checkout=bundle.checkout, paid_access=bundle.paid_access, settlement=bundle.settlement)
        app, owner, alien = commercial_app(tmp_path, e, strict=True)
        headers, other = {"X-API-Key": owner}, {"X-API-Key": alien}
        endpoint = "/business-workspace/commercial/orders/" + order.order_id + "/reconcile"
        projection = _RefundEventSpineProjection(store)
        from shared.types import utc_now
        recorded_at = utc_now()
        def record(ref, amount, inv=invoice, business="business-a"):
            result = RefundResult(tenant_id=inv.tenant_id, invoice_id=inv.invoice_id, refund_id="local-" + ref,
                amount_minor=amount, currency="RUB", provider_name="yookassa", external_reference=ref,
                metadata={"business_id": business}, processed_at=recorded_at)
            return projection.project(invoice=inv, result=result)
        first = record("refund-1", 10000)
        assert record("refund-1", 10000) == first
        record("other-order", 5000, inv=replace(invoice, invoice_id="foreign-invoice"))
        refunds["refund-1"] = {"id": "refund-1", "payment_id": "payment-1", "status": "succeeded",
                                "amount": {"currency": "RUB", "value": "100.00"}}
        snapshot["refunded_amount"] = {"currency": "RUB", "value": "150.00"}
        with TestClient(app, base_url="https://testserver") as client:
            def readback():
                result = client.post(endpoint, headers=headers, json={})
                assert result.status_code == 200, result.text
                return result.json()
            partial = readback()
            assert partial["refund_observation_status"] == "refund_history_incomplete"
            assert partial["verified_refunded_minor"] is None and partial["verified_net_minor"] is None
            assert "read:other-order" not in calls
            second = record("refund-2", 5000)
            refunds["refund-2"] = {"id": "refund-2", "payment_id": "foreign-payment", "status": "succeeded",
                                 "amount": {"currency": "RUB", "value": "50.00"}}
            mismatch = readback()
            assert mismatch["refund_observation_status"] == "refund_record_provider_mismatch"
            assert mismatch["verified_net_minor"] is None
            refunds["refund-2"].update(payment_id="payment-1", status="succeeded")
            refunds["refund-2"]["amount"]["value"] = "51.00"
            assert readback()["verified_net_minor"] is None
            refunds["refund-2"]["amount"]["value"] = "50.00"
            refunds["refund-2"]["amount"]["currency"] = "USD"
            assert readback()["verified_refunded_minor"] is None
            refunds["refund-2"]["amount"]["currency"] = "RUB"
            refunds["refund-2"]["status"] = "pending"
            assert readback()["refund_observation_status"] == "refund_pending"
            refunds["refund-2"]["status"] = "succeeded"
            snapshot["test"] = True
            assert client.post(endpoint, headers=headers, json={}).status_code == 409
            snapshot["test"] = False
            snapshot["recipient"] = {"account_id": "foreign"}
            assert client.post(endpoint, headers=headers, json={}).status_code == 409
            snapshot["recipient"] = {"account_id": "merchant-a"}
            snapshot["refunded_amount"]["value"] = "150.001"
            with pytest.raises(RuntimeError, match="refund_amount_invalid"):
                bundle.settlement.reconcile(**scope, order_id=order.order_id)
            snapshot["refunded_amount"]["value"] = "150.00"
            verified = readback()
            assert verified["provider_verified"] and verified["billing_status"] == "credited"
            assert verified["verified_refunded_minor"] == 15000 and verified["verified_net_minor"] == 74000
            assert verified["refund_evidence_ids"] == sorted((first, second))
            assert verified["refund_observation_status"] == "complete_payment_lifetime"
            assert verified["refund_observed_at"] and not verified["attribution"]["payload"]["verified"]
            # Even a new configured merchant must match the original immutable capture merchant.
            switched = build_yookassa_commercial_bundle(purchases=purchases, event_store=store,
                idempotency_store=claims, merchant_id="foreign", sealed_create_payment=create, sealed_fetch_payment=read,
                sealed_fetch_refund=read_refund)
            snapshot["recipient"] = {"account_id": "foreign"}
            with pytest.raises(RuntimeError, match="without_matching_proof"):
                switched.settlement.reconcile(**scope, order_id=order.order_id)
            snapshot["recipient"] = {"account_id": "merchant-a"}
            prior = list(calls)
            assert client.post(endpoint, headers=other, json={}).status_code == 404
            assert client.post(endpoint, headers=headers, json={"refund_id": "forged"}).status_code == 422
            assert calls == prior
        facts = list(store.iter_events(tenant_id="tenant-a", start_ms=0))

    # Actual SQLite reopen, same retained canonical refund facts and no new mutation.
    with store, TestClient(app, base_url="https://testserver") as client:
        replay = client.post(endpoint, headers=headers, json={})
        assert replay.status_code == 200, replay.text
        assert replay.json()["refund_evidence_ids"] == verified["refund_evidence_ids"]
        assert replay.json()["verified_net_minor"] == verified["verified_net_minor"]
        report = client.get("/business-workspace/commercial/funnel-metrics", headers=headers).json()
        assert report["verified_gross_captured_minor_by_currency"] == {"RUB": 89000}
        assert report["verified_net_minor_by_currency"] is None
        assert not bundle.paid_access.require_access(**scope, customer_id="customer-a", program_id=program["id"])
        assert list(store.iter_events(tenant_id="tenant-a", start_ms=0)) == facts
        assert calls.count("create-fixture") == 1
        duplicate = RefundResult(tenant_id=invoice.tenant_id, invoice_id=invoice.invoice_id,
            refund_id="second-local-id-same-provider-ref", amount_minor=10000, currency="RUB",
            provider_name="yookassa", external_reference="refund-1", metadata={"business_id": invoice.business_id})
        projection.project(invoice=invoice, result=duplicate)
        duplicate_read = client.post(endpoint, headers=headers, json={}).json()
        assert duplicate_read["refund_observation_status"] == "refund_records_invalid"
        assert duplicate_read["verified_refunded_minor"] is None and duplicate_read["verified_net_minor"] is None


def test_legacy_mode_unknown_not_counted_until_exact_live_same_payment_observation(tmp_path, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.integration.api.test_phase18_paid_program_commercial_journey import commercial_app
    from tests.integration.api.test_phase18_stars_dual_commercial_journey import _environment
    from tests.integration.api.test_phase18_webinar_participant_journey import owner_access

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    store = SqliteEventStore(str(tmp_path / "events.sqlite"))
    claims = SQLiteIdempotencyStore(tmp_path / "claims.sqlite")
    snapshot, calls, revoke_during_read = {}, [], [False]
    def create(**req):
        calls.append(("create-fixture", req["idempotency_key"]))
        snapshot.update(id="legacy-payment", status="pending", paid=False,
            test=snapshot.get("test", True), recipient={"account_id": "live-shop"},
            amount={"value": "890.00", "currency": "RUB"}, metadata=req["metadata"],
            confirmation={"confirmation_url": "https://sandbox.example/fixture"})
        return dict(snapshot)
    def read(payment_id):
        calls.append(("read", payment_id))
        if revoke_during_read[0]:
            revoke_during_read[0] = False
            owner_access(store, "tenant-a", "business-a", False)
        return dict(snapshot)

    with store:
        scope, _, _, purchases, program = _environment(events=store, claims=claims)
        order = purchases.prepare_purchase(**scope, lead_id="lead-a", customer_id="customer-a", program_id=program["id"],
                                          offer_id="course", idempotency_key="legacy-buyer")
        bundle = build_yookassa_commercial_bundle(purchases=purchases, event_store=store,
            idempotency_store=claims, merchant_id="live-shop", sealed_create_payment=create, sealed_fetch_payment=read)
        for business, actor in (("business-a", "owner-a"), ("business-b", "owner-b")):
            OrganizationRegistry(event_store=store, idempotency_store=claims).create(
                tenant_id="tenant-a", business_id=business, organization_id=business,
                name=business, idempotency_key="org-" + business)
            owner_access(store, "tenant-a", business, True, actor=actor)
        e = SimpleNamespace(events=store, purchases=purchases, programs=purchases.programs, checkout=bundle.checkout,
                            paid_access=bundle.paid_access, settlement=bundle.settlement)
        app, owner, alien = commercial_app(tmp_path, e, strict=True)
        headers, other = {"X-API-Key": owner}, {"X-API-Key": alien}
        endpoint = "/business-workspace/commercial/orders/" + order.order_id
        report_path = "/business-workspace/commercial/funnel-metrics"
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post(endpoint + "/checkout", headers=headers)
            assert response.status_code == 409 and response.json()["detail"] == "commercial_yookassa_live_merchant_required"
            assert bundle.checkout._saved(**scope, order_id=order.order_id) is None
            snapshot["test"] = False
            assert client.post(endpoint + "/checkout", headers=headers).status_code == 200
            assert calls[0][1] == calls[1][1]  # no new checkout identity after rejected provider response
            snapshot.update(status="succeeded", paid=True, captured_at="2026-10-13T12:00:00Z", test=True)
            assert client.post(endpoint + "/reconcile", headers=headers, json={}).status_code == 409
            assert purchases.invoices.get(**scope, invoice_id=order.invoice_id).paid_minor == 0
            # Reconstruct a real legacy canonical capture with absent mode only.
            payment_id = "yookassa:payment:legacy-payment"
            digest = sha256(b"live-shop").hexdigest()
            purchases.invoices.record_payment(**scope, invoice_id=order.invoice_id, amount_minor=89000,
                idempotency_key="legacy-original", event_metadata={"evidence_ids": (payment_id,),
                "provenance": {"authority": "verified_psp", "provider": "yookassa", "merchant_digest": digest,
                               "external_reference_digest": sha256(b"legacy-payment").hexdigest()}})
            # Legacy evidence alone cannot create a new live entitlement.
            import pytest
            with pytest.raises(ValueError, match="live_merchant_required"):
                bundle.paid_access.require_access(**scope, customer_id="customer-a", program_id=program["id"])
            unknown = client.get(report_path, headers=headers).json()
            assert unknown["verified_gross_captured_minor_by_currency"] == {}
            assert unknown["legacy_payment_provenance_unknown_minor_by_currency"] == {"RUB": 89000}
            assert unknown["currently_eligible_order_count"] == 0
            assert unknown["current_legacy_eligible_minor_by_currency"] == {}
            snapshot["test"] = False
            assert bundle.paid_access.require_access(**scope, customer_id="customer-a", program_id=program["id"])
            before = client.get(report_path, headers=headers).json()
            assert before["verified_gross_captured_minor_by_currency"] == {}
            assert before["legacy_payment_provenance_unknown_minor_by_currency"] == {"RUB": 89000}
            assert before["legacy_payment_provenance_unknown_order_count"] == 1
            assert before["currently_eligible_order_count"] == 1
            assert before["current_eligible_minor_by_currency"] == {}
            assert before["current_legacy_eligible_minor_by_currency"] == {"RUB": 89000}
            paid = purchases.invoices.get(**scope, invoice_id=order.invoice_id)
            before_events = list(store.iter_events(tenant_id="tenant-a", start_ms=0))
            # Foreign owner cannot request observation or discover evidence.
            earlier = list(calls)
            assert client.post(endpoint + "/reconcile", headers=other, json={}).status_code == 404
            assert calls == earlier
            assert client.get(report_path, headers=other).json()["legacy_payment_provenance_unknown_minor_by_currency"] == {}
            assert client.post(endpoint + "/reconcile", headers=headers, json={"live_merchant_verified": True}).status_code == 422
            revoke_during_read[0] = True
            assert client.post(endpoint + "/reconcile", headers=headers, json={}).status_code == 403
            assert not any((event.get("payload") or {}).get("fact_type") == "invoice.live_merchant_verified"
                           for event in store.iter_events(tenant_id="tenant-a", start_ms=0))
            owner_access(store, "tenant-a", "business-a", True)
            before_events = list(store.iter_events(tenant_id="tenant-a", start_ms=0))
            receipt = client.post(endpoint + "/reconcile", headers=headers, json={})
            assert receipt.status_code == 200, receipt.text
            assert receipt.json()["provider_verified"] and receipt.json()["evidence_id"] == payment_id
            assert client.post(endpoint + "/reconcile", headers=headers, json={}).json() == receipt.json()
            # Freeze only request observation clock; exact full-response replay assertion remains.
            import time

            from adapters.api.fastapi import business_workspace_commercial_routes as routes
            instant = time.time_ns()
            monkeypatch.setattr(routes, "time", SimpleNamespace(time_ns=lambda: instant))
            after = client.get(report_path, headers=headers).json()
            assert after["verified_gross_captured_minor_by_currency"] == {"RUB": 89000}
            assert after["current_eligible_minor_by_currency"] == {"RUB": 89000}
            assert after["current_legacy_eligible_minor_by_currency"] == {}
            assert after["legacy_payment_provenance_unknown_minor_by_currency"] == {}
            assert after["currently_eligible_order_count"] == 1
            assert purchases.invoices.get(**scope, invoice_id=order.invoice_id) == paid
        durable = list(store.iter_events(tenant_id="tenant-a", start_ms=0))
        assert len(durable) == len(before_events) + 1
        assert all(event in durable for event in before_events)
        observations = [event for event in durable if (event.get("payload") or {}).get("fact_type") == "invoice.live_merchant_verified"]
        assert len(observations) == 1 and observations[0]["source"] == "invoice_registry"
        assert sum((event.get("payload") or {}).get("fact_type") == "invoice.payment_recorded" for event in durable) == 1
    with store, TestClient(app, base_url="https://testserver") as client:
        assert client.get(report_path, headers=headers).json() == after
        assert client.post(endpoint + "/reconcile", headers=headers, json={}).json() == receipt.json()
        assert list(store.iter_events(tenant_id="tenant-a", start_ms=0)) == durable
        # A normal lifecycle transition remains compatible with observation-only facts.
        closed = purchases.invoices.credit(**scope, invoice_id=order.invoice_id, idempotency_key="late-credit")
        assert closed.status.value == "credited" and closed.paid_minor == 89000
        assert client.get(report_path, headers=headers).json()["verified_gross_captured_minor_by_currency"] == {"RUB": 89000}
        assert not bundle.paid_access.require_access(**scope, customer_id="customer-a", program_id=program["id"])
        owner_access(store, "tenant-a", "business-a", False)
        earlier = list(calls)
        assert client.post(endpoint + "/reconcile", headers=headers, json={}).status_code == 403
        assert calls == earlier
