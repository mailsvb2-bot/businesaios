"""RUB/YooKassa and XTR/Stars share canonical checkout, invoice and entitlement."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from application.commerce.phase18_commercial_checkout import (
    build_dual_commercial_merchant_bundle,
    build_telegram_stars_commercial_bundle,
)
from application.commerce.phase18_commercial_order import CommercialProgramPurchaseService
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.lead.registry import LeadRegistry
from billing.invoice_registry import InvoiceRegistry
from core.offers.offer_types import OfferSummary
from lead_outcomes.client_outcome_order_store import OrderStore
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.event_store.memory_event_store import MemoryEventStore
from tests.integration.api.test_phase18_commercial_settlement_journey import Customers


class DualPriceOffers:
    def resolve(self, *, key):
        return SimpleNamespace(
            id="catalog-a",
            list_offers=lambda: [OfferSummary(
                offer_id="course", title="Course",
                base_price_rub=890, meta={
                    "program_id": key.product_id, "business_id": key.business_id,
                    "price_stars": 42,
                },
            )],
        )


def _environment(*, events=None, claims=None):
    scope = dict(tenant_id="tenant-a", business_id="business-a")
    events = MemoryEventStore() if events is None else events
    claims = InMemoryIdempotencyStore() if claims is None else claims
    leads = LeadRegistry(event_store=events, idempotency_store=claims)
    leads.create(
        **scope, lead_id="lead-a", customer_id="customer-a",
        conversation_id="conversation-a", channel="telegram", source="telegram",
        idempotency_key="lead-a", status="new",
    )
    programs = ProgramPublicationRegistry(event_store=events, idempotency_store=claims)
    program = programs.publish(
        **scope, actor_id="owner-a", title="Course", access_mode="paid",
        lessons=[{"title": "Lesson", "content_kind": "text", "content_ref": "Lesson text"}],
        idempotency_key="course",
    )
    purchases = CommercialProgramPurchaseService(
        leads=leads, customers=Customers(), programs=programs, offers=DualPriceOffers(),
        orders=OrderStore(event_store=events),
        invoices=InvoiceRegistry(event_store=events, idempotency_store=claims),
    )
    return scope, events, claims, purchases, program


def _stars(*, scope, events, claims, purchases, transactions):
    return build_telegram_stars_commercial_bundle(
        purchases=purchases, event_store=events, idempotency_store=claims,
        bot_id="bot-987", signing_secret=b"s" * 32,
        payer_resolver=lambda **kwargs: 183,
        sealed_create_invoice_link=lambda **kwargs: "https://t.me/$test-invoice",
        sealed_read_transactions=lambda: tuple(transactions),
    )


def _transaction(payload, *, charge="charge-1"):
    return {
        "id": charge, "amount": 42, "date": 1791970000,
        "source": {
            "type": "user", "transaction_type": "invoice_payment",
            "user": {"id": 183}, "invoice_payload": payload,
        },
    }


def test_stars_invoice_reconciliation_payment_replay_refund_and_restart():
    scope, events, claims, purchases, program = _environment()
    order = purchases.prepare_purchase(
        **scope, lead_id="lead-a", customer_id="customer-a",
        program_id=program["id"], offer_id="course",
        idempotency_key="buyer-stars", currency="XTR",
    )
    assert order.amount_minor == 42 and order.currency == "XTR"
    assert purchases.priced_offer(
        **scope, program_id=program["id"], offer_id="course", currency="RUB",
    ).amount_minor == 89000
    with pytest.raises(ValueError, match="idempotency_conflict"):
        purchases.prepare_purchase(
            **scope, lead_id="lead-a", customer_id="customer-a",
            program_id=program["id"], offer_id="course",
            idempotency_key="buyer-stars", currency="RUB",
        )
    transactions = []
    bound = _stars(
        scope=scope, events=events, claims=claims,
        purchases=purchases, transactions=transactions,
    )
    checkout = bound.checkout.open_checkout(**scope, order_id=order.order_id)
    assert checkout.currency == "XTR" and checkout.provider_name == "telegram_stars"
    assert checkout.checkout_url == "https://t.me/$test-invoice"
    assert bound.settlement.reconcile(**scope, order_id=order.order_id).provider_verified is False
    assert bound.paid_access.require_access(
        **scope, program_id=program["id"], customer_id="customer-a",
    ) is False

    transactions.append(_transaction(checkout.external_reference))
    confirmed = bound.settlement.reconcile(**scope, order_id=order.order_id)
    assert confirmed.provider_verified is True and confirmed.paid_minor == 42
    assert bound.settlement.reconcile(**scope, order_id=order.order_id) == confirmed
    assert bound.paid_access.require_access(
        **scope, program_id=program["id"], customer_id="customer-a",
    ) is True
    restarted = _stars(
        scope=scope, events=events, claims=claims, purchases=purchases,
        transactions=transactions,
    )
    assert restarted.checkout.open_checkout(**scope, order_id=order.order_id) == checkout
    assert restarted.settlement.reconcile(**scope, order_id=order.order_id) == confirmed

    transactions.append({
        "id": "charge-1", "amount": -42,
        "receiver": {"type": "user", "user": {"id": 183}},
    })
    assert restarted.paid_access.require_access(
        **scope, program_id=program["id"], customer_id="customer-a",
    ) is False
    assert restarted.settlement.reconcile(
        **scope, order_id=order.order_id,
    ).provider_verified is False
    assert purchases.invoices.get(
        **scope, invoice_id=order.invoice_id,
    ).paid_minor == 42


def test_two_providers_keep_one_invoice_owner_and_strict_provider_scope():
    scope, events, claims, purchases, program = _environment()
    transactions = []
    payment = {}

    def create_yookassa(**kwargs):
        payment.update({
            "id": "rub-payment-1", "status": "pending", "paid": False, "test": False,
            "recipient": {"account_id": "rub-shop"},
            "amount": {"value": "890.00", "currency": "RUB"},
            "confirmation": {"confirmation_url": "https://yookassa.ru/checkout/rub"},
            "metadata": kwargs["metadata"],
        })
        return dict(payment)

    combined = build_dual_commercial_merchant_bundle(
        purchases=purchases, event_store=events, idempotency_store=claims,
        merchant_id="rub-shop", sealed_create_payment=create_yookassa,
        sealed_fetch_payment=lambda _id: dict(payment),
        bot_id="stars-bot", signing_secret=b"s" * 32,
        payer_resolver=lambda **kwargs: 183,
        sealed_create_invoice_link=lambda **kwargs: "https://t.me/$stars",
        sealed_read_transactions=lambda: tuple(transactions),
    )
    orders = {}
    for currency in ("RUB", "XTR"):
        orders[currency] = purchases.prepare_purchase(
            **scope, lead_id="lead-a", customer_id="customer-a",
            program_id=program["id"], offer_id="course",
            idempotency_key=f"buyer-{currency}", currency=currency,
        )
        checkout = combined.checkout.open_checkout(
            **scope, order_id=orders[currency].order_id,
        )
        assert checkout.currency == currency
        assert checkout.provider_name == (
            "yookassa" if currency == "RUB" else "telegram_stars"
        )
    assert combined.settlement.reconcile(
        **scope, order_id=orders["XTR"].order_id,
    ).provider_verified is False
    xtr = combined.checkout._saved(
        **scope, order_id=orders["XTR"].order_id,
    )
    transactions.append(_transaction(xtr.external_reference))
    assert combined.settlement.reconcile(
        **scope, order_id=orders["XTR"].order_id,
    ).provider_verified is True
    assert combined.settlement.reconcile(
        **scope, order_id=orders["RUB"].order_id,
    ).provider_verified is False
    payment.update(status="succeeded", paid=True, captured_at="2026-10-14T13:00:00Z")
    assert combined.settlement.reconcile(
        **scope, order_id=orders["RUB"].order_id,
    ).provider_verified is True
    assert purchases.invoices.get(
        **scope, invoice_id=orders["RUB"].invoice_id,
    ).paid_minor == 89000
    assert purchases.invoices.get(
        **scope, invoice_id=orders["XTR"].invoice_id,
    ).paid_minor == 42


@pytest.mark.parametrize("dual", [False, True])
def test_sealed_executor_merchant_assembly_keeps_actual_transport_and_single_purchase_owner(monkeypatch, dual):
    from runtime.executor import (
        build_sealed_commercial_merchant_bundle,
        build_sealed_dual_commercial_merchant_bundle,
    )

    # No real network/provider secrets: both assemblies must pass the same
    # injected transport through the actual sealed client and canonical Billing.
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BUSINESAIOS_ALLOW_NETWORK", "0")
    monkeypatch.setenv("YOOKASSA_SHOP_ID", "fixture-shop")
    monkeypatch.setenv("YOOKASSA_SECRET_KEY", "fixture-only")
    monkeypatch.setenv("YOOKASSA_API_BASE", "https://api.yookassa.ru")
    monkeypatch.setenv("YOOKASSA_RETURN_URL", "https://shop.example/return")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fixture-only")
    monkeypatch.setenv("TELEGRAM_STARS_SIGNING_KEY", "x" * 32)

    class Transport:
        def __init__(self):
            self.payment = {}
            self.refunds = {}
            self.calls = []
            self.transactions = []

        async def get_json(self, *, url, headers, params, timeout_s):
            self.calls.append(("GET", url))
            if url.endswith("/getMe"):
                return SimpleNamespace(status=200, json={"ok": True, "result": {"id": 987, "is_bot": True}}, text="")
            assert headers["Authorization"].startswith("Basic ")
            if "/v3/refunds/" in url:
                return SimpleNamespace(status=200, json=dict(self.refunds[url.rsplit("/", 1)[-1]]), text="")
            assert url == "https://api.yookassa.ru/v3/payments/fixture-payment"
            return SimpleNamespace(status=200, json=dict(self.payment), text="")

        async def post_json(self, *, url, headers, data, timeout_s):
            self.calls.append(("POST", url))
            if url.endswith("/createInvoiceLink"):
                assert data["currency"] == "XTR"
                self.invoice_payload = data["payload"]
                return SimpleNamespace(status=200, json={"ok": True, "result": "https://t.me/$fixture"}, text="")
            if url.endswith("/getStarTransactions"):
                return SimpleNamespace(status=200, json={"ok": True, "result": {"transactions": self.transactions}}, text="")
            assert url == "https://api.yookassa.ru/v3/payments"
            assert headers["Authorization"].startswith("Basic ") and headers["Idempotence-Key"]
            assert data["amount"] == {"value": "890.00", "currency": "RUB"}
            self.payment = {
                "id": "fixture-payment", "status": "pending", "paid": False, "test": False,
                "recipient": {"account_id": "fixture-shop"},
                "amount": data["amount"], "metadata": data["metadata"],
                "confirmation": {"confirmation_url": "https://yookassa.ru/checkout/fixture"},
            }
            return SimpleNamespace(status=200, json=dict(self.payment), text="")

    scope, events, claims, purchases, program = _environment()
    transport = Transport()
    factory = build_sealed_dual_commercial_merchant_bundle if dual else build_sealed_commercial_merchant_bundle
    kwargs = {"payer_resolver": lambda **kw: 183} if dual else {}
    bound = factory(purchases=purchases, event_store=events, idempotency_store=claims,
                    transport=transport, **kwargs)
    order = purchases.prepare_purchase(
        **scope, lead_id="lead-a", customer_id="customer-a", program_id=program["id"],
        offer_id="course", idempotency_key="rub-owner-fixture", currency="RUB",
    )
    checkout = bound.checkout.open_checkout(**scope, order_id=order.order_id)
    assert checkout.external_reference == "fixture-payment"
    assert bound.checkout.open_checkout(**scope, order_id=order.order_id) == checkout
    assert transport.calls.count(("POST", "https://api.yookassa.ru/v3/payments")) == 1
    assert transport.payment["metadata"]["invoice_id"] == order.invoice_id
    assert bound.settlement.reconcile(**scope, order_id=order.order_id).provider_verified is False
    transport.payment.update(status="succeeded", paid=True, captured_at="2026-10-14T13:00:00Z")
    assert bound.settlement.reconcile(**scope, order_id=order.order_id).provider_verified is True
    assert bound.paid_access.require_access(**scope, program_id=program["id"], customer_id="customer-a") is True
    if dual:
        stars = purchases.prepare_purchase(
            **scope, lead_id="lead-a", customer_id="customer-a", program_id=program["id"],
            offer_id="course", idempotency_key="xtr-owner-fixture", currency="XTR",
        )
        xtr_checkout = bound.checkout.open_checkout(**scope, order_id=stars.order_id)
        assert xtr_checkout.provider_name == "telegram_stars" and xtr_checkout.currency == "XTR"
        transport.transactions.append(_transaction(transport.invoice_payload))
        assert bound.settlement.reconcile(**scope, order_id=stars.order_id).provider_verified is True
        assert purchases.invoices.get(**scope, invoice_id=stars.invoice_id).paid_minor == 42
    assert purchases.invoices.get(**scope, invoice_id=order.invoice_id).paid_minor == 89000

    # Synthetic historical refund record and official read-only GET, via both
    # sealed single and dual merchant assemblies. No payment/refund creation.
    from billing.recovery_contracts import RefundResult
    from billing.refund_orchestrator import _RefundEventSpineProjection
    invoice = purchases.invoices.get(**scope, invoice_id=order.invoice_id)
    record = RefundResult(tenant_id=scope["tenant_id"], invoice_id=invoice.invoice_id,
        refund_id="local-refund", amount_minor=10000, currency="RUB", provider_name="yookassa",
        external_reference="refund-1", metadata={"business_id": scope["business_id"]})
    event_id = _RefundEventSpineProjection(events).project(invoice=invoice, result=record)
    transport.payment.update(test=False, recipient={"account_id": "fixture-shop"},
        refunded_amount={"value": "100.00", "currency": "RUB"})
    transport.refunds["refund-1"] = {"id": "refund-1", "payment_id": "fixture-payment",
                                    "status": "succeeded", "amount": {"currency": "RUB", "value": "100.00"}}
    refunded = bound.settlement.reconcile(**scope, order_id=order.order_id)
    assert refunded.verified_refunded_minor == 10000 and refunded.verified_net_minor == 79000
    assert refunded.refund_evidence_ids == (event_id,)
    assert transport.calls.count(("GET", "https://api.yookassa.ru/v3/refunds/refund-1")) == 1
    assert not any(method == "POST" and "/v3/refunds" in url for method, url in transport.calls)

    prior = list(transport.calls)
    monkeypatch.setenv("YOOKASSA_SHOP_ID", "different-shop")
    with pytest.raises(RuntimeError, match="credentials_or_origin_invalid"):
        bound.settlement.reconcile(**scope, order_id=order.order_id)
    assert transport.calls == prior
    monkeypatch.setenv("YOOKASSA_SHOP_ID", "fixture-shop")
    monkeypatch.setenv("YOOKASSA_SECRET_KEY", "")
    prior = list(transport.calls)
    with pytest.raises(RuntimeError, match="commercial_merchant_configuration_missing"):
        factory(purchases=purchases, event_store=events, idempotency_store=claims,
                transport=transport, **kwargs)
    assert transport.calls == prior


@pytest.mark.parametrize(
    ("rub", "stars", "owner"),
    [(False, False, None), (True, False, "commercial"),
     (False, True, "stars_commercial"), (True, True, "dual_commercial")],
)
def test_canonical_commerce_opt_in_uses_one_sealed_merchant_owner(monkeypatch, rub, stars, owner):
    from runtime import executor
    from runtime.executor_api_support import build_canonical_program_commerce

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("BUSINESAIOS_ALLOW_NETWORK", "0")
    monkeypatch.setenv("BUSINESAIOS_COMMERCIAL_PSP_ENABLED", str(int(rub)))
    monkeypatch.setenv("BUSINESAIOS_COMMERCIAL_STARS_ENABLED", str(int(stars)))
    _, events, claims, old_purchases, _ = _environment()
    checkout, settlement = object(), object()
    access = SimpleNamespace(require_access=lambda **scope: False)
    bundle = SimpleNamespace(checkout=checkout, settlement=settlement, paid_access=access)
    calls = []

    def builder(name):
        def compose(**kwargs):
            calls.append((name, kwargs))
            return bundle
        return compose

    for name in ("commercial", "stars_commercial", "dual_commercial"):
        monkeypatch.setattr(executor, f"build_sealed_{name}_merchant_bundle", builder(name))

    programs, purchases, actual_checkout, actual_settlement, actual_access = build_canonical_program_commerce(
        event_store=events, idempotency_store=claims, canonical_customers=old_purchases.customers,
    )
    if owner is None:
        assert calls == []
        assert actual_checkout is actual_settlement is actual_access is None
        return
    [(actual_owner, kwargs)] = calls
    assert actual_owner == owner
    assert kwargs["purchases"] is purchases
    assert kwargs["event_store"] is events
    assert kwargs["idempotency_store"] is claims
    assert ("payer_resolver" in kwargs) == stars
    if stars:
        assert callable(kwargs["payer_resolver"])
    assert actual_checkout is checkout and actual_settlement is settlement and actual_access is access
    assert programs._paid_access_authority is access
