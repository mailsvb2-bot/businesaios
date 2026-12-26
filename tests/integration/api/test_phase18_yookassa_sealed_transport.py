"""Checkout-to-authoritative-GET contract at the existing sealed transport boundary."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from runtime._internal.effects_clients import yookassa_client as merchant


def test_authenticated_create_and_read_use_exact_merchant_api_and_idempotency(monkeypatch):
    calls = []
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("shop-1", "secret-test", "https://api.yookassa.ru"))
    monkeypatch.setattr(merchant, "env_str",
                        lambda key, default="": "https://shop.example/return")

    def fake_http(method, url, payload, *, headers, **kwargs):
        calls.append((method, url, payload, headers))
        assert headers["Authorization"].startswith("Basic ")
        if method == "POST":
            return {"id": "payment-1", "status": "pending"}
        return {"id": "payment-1", "status": "succeeded",
                "paid": True, "captured_at": "2026-10-13T12:00:00Z"}

    monkeypatch.setattr(merchant, "http_json", fake_http)
    metadata = {"tenant_id": "tenant-a", "business_id": "business-a",
                "order_id": "order-a", "invoice_id": "invoice-a",
                "program_id": "program-a"}
    merchant.create_merchant_payment(
        amount_minor=89000, currency="RUB", customer_id="customer-a",
        description="Published program", idempotency_key="checkout-order-a",
        metadata=metadata,
    )
    response = merchant.fetch_merchant_payment("payment-1")
    assert response["paid"] is True
    assert len(calls) == 2
    assert calls[0][0:2] == ("POST", "https://api.yookassa.ru/v3/payments")
    assert calls[0][2]["amount"] == {"value": "890.00", "currency": "RUB"}
    assert calls[0][2]["metadata"]["order_id"] == "order-a"
    assert calls[0][3]["Idempotence-Key"] == "checkout-order-a"
    assert calls[1][0:2] == ("GET", "https://api.yookassa.ru/v3/payments/payment-1")
    assert calls[1][2] is None


@pytest.mark.parametrize("url", [
    "http://shop.example/return", "https://example.com/return", "",
])
def test_bad_return_url_never_creates_payment(monkeypatch, url):
    monkeypatch.setattr(merchant, "env_str", lambda key, default="": url)
    monkeypatch.setattr(merchant, "http_json", Mock(side_effect=AssertionError("network forbidden")))
    with pytest.raises(RuntimeError, match="return_url"):
        merchant.create_merchant_payment(
            amount_minor=100, currency="RUB", customer_id="customer",
            description="Product", idempotency_key="once", metadata={},
        )


@pytest.mark.parametrize("id_", ["../refunds", "id?secret=x", "", "/payment-1"])
def test_payment_reference_cannot_escape_merchant_endpoint(id_):
    with pytest.raises(ValueError, match="payment_id_invalid"):
        merchant.fetch_merchant_payment(id_)


def test_mismatched_authenticated_response_cannot_claim_payment(monkeypatch):
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("shop-1", "secret-test", "https://api.yookassa.ru"))
    monkeypatch.setattr(merchant, "http_json", lambda *args, **kwargs: {
        "id": "different-payment", "status": "succeeded", "paid": True,
    })
    with pytest.raises(RuntimeError, match="payment_response_invalid"):
        merchant.fetch_merchant_payment("payment-1")


def test_untrusted_merchant_origin_is_rejected_before_network(monkeypatch):
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("shop-1", "secret-test", "https://untrusted.example"))
    monkeypatch.setattr(merchant, "http_json", Mock(side_effect=AssertionError("network forbidden")))
    with pytest.raises(RuntimeError, match="credentials_or_origin_invalid"):
        merchant.fetch_merchant_payment("payment-1")


def test_authenticated_refund_get_requires_exact_merchant_receipt(monkeypatch):
    calls = []
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("shop-1", "secret-test", "https://api.yookassa.ru"))

    def provider(method, url, payload, *, headers, **kwargs):
        calls.append((method, url, payload, headers))
        return {
            "id": "refund-1", "payment_id": "payment-1", "status": "succeeded",
            "amount": {"value": "10.00", "currency": "RUB"},
        }

    monkeypatch.setattr(merchant, "http_json", provider)
    proof = merchant.fetch_merchant_refund("refund-1")
    assert proof["payment_id"] == "payment-1"
    assert calls[0][0:3] == (
        "GET", "https://api.yookassa.ru/v3/refunds/refund-1", None,
    )
    assert calls[0][3]["Authorization"].startswith("Basic ")


@pytest.mark.parametrize("body", [
    {"id": "other", "payment_id": "payment-1", "status": "succeeded",
     "amount": {"value": "10.00", "currency": "RUB"}},
    {"id": "refund-1", "payment_id": "", "status": "succeeded",
     "amount": {"value": "10.00", "currency": "RUB"}},
    {"id": "refund-1", "payment_id": "payment-1", "status": "unknown",
     "amount": {"value": "10.00", "currency": "RUB"}},
    {"id": "refund-1", "payment_id": "payment-1", "status": "succeeded",
     "amount": {"value": "10.00", "currency": "USD"}},
])
def test_refund_provider_provenance_cannot_be_forged(monkeypatch, body):
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("shop-1", "secret-test", "https://api.yookassa.ru"))
    monkeypatch.setattr(merchant, "http_json", lambda *args, **kwargs: body)
    with pytest.raises(RuntimeError, match="refund_"):
        merchant.fetch_merchant_refund("refund-1")


@pytest.mark.parametrize("id_", ["../payments", "id?token=x", "", "/refund-1"])
def test_refund_reference_never_escapes_merchant_endpoint(monkeypatch, id_):
    monkeypatch.setattr(merchant, "http_json", Mock(side_effect=AssertionError("network forbidden")))
    with pytest.raises(ValueError, match="refund_id_invalid"):
        merchant.fetch_merchant_refund(id_)


def test_changed_bound_merchant_blocks_all_sealed_commercial_calls_before_network(monkeypatch):
    monkeypatch.setattr(merchant, "resolve_credentials",
                        lambda: ("different-shop", "secret-test", "https://api.yookassa.ru"))
    monkeypatch.setattr(merchant, "env_str", lambda key, default="": "https://shop.example/return")
    network = Mock(side_effect=AssertionError("network forbidden"))
    monkeypatch.setattr(merchant, "http_json", network)
    with pytest.raises(RuntimeError, match="credentials_or_origin_invalid"):
        merchant.create_merchant_payment(amount_minor=100, currency="RUB", customer_id="customer",
            description="Product", idempotency_key="once", metadata={}, expected_merchant_id="original-shop")
    with pytest.raises(RuntimeError, match="credentials_or_origin_invalid"):
        merchant.fetch_merchant_payment("payment-1", expected_merchant_id="original-shop")
    with pytest.raises(RuntimeError, match="credentials_or_origin_invalid"):
        merchant.fetch_merchant_refund("refund-1", expected_merchant_id="original-shop")
    network.assert_not_called()
