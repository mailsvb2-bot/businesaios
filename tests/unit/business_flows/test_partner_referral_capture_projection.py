"""Partner referral gross-capture association, with no external provider calls."""
from types import SimpleNamespace

import pytest

from application.business_autonomy.provider_messaging_binding import PRIVATE_CUSTOMER_REPLY_RECIPIENTS
from application.business_flows import bookings, partners
from application.business_flows.promotion_attribution import verified_partner_referral_captures
from contracts.messaging_channels import slack_event_account

SCOPE = {"tenant_id": "t", "business_id": "b"}
PARTNER = partners.parse_partner("Test Partner | services | 10 | opted_in |")
OTHER_PARTNER = partners.parse_partner("Other Partner | services | 11 | opted_in |")
HISTORY = [(1, {**SCOPE, **PARTNER}), (2, {**SCOPE, **OTHER_PARTNER})]
LEAD = SimpleNamespace(lead_id="l", customer_id="c", channel="telegram", created_at_ms=10)
ORDER = {"order_id": "o", "provider_verified": True, "strict_capture_verified": True,
         "paid_minor": 500, "invoice_id": "i", "lead_id": "l", "customer_id": "c",
         "order_created_at_ms": 30, "currency": "RUB", "current_payment_eligible": True}
VISIT = {**SCOPE, "step": "partner_referral_opened", "partner_id": PARTNER["partner_id"],
         "customer_id": "123", "crm_customer_id": "c", "crm_lead_id": "l"}


def report(visits, *, orders=None, history=None, lead=LEAD):
    return verified_partner_referral_captures(
        HISTORY if history is None else history, visits, leads=[lead],
        orders=[ORDER] if orders is None else orders, **SCOPE,
    )


@pytest.mark.parametrize(("visits", "reason"), [
    ([(20, VISIT), (21, {**VISIT, "partner_id": OTHER_PARTNER["partner_id"]})], "ambiguous_partner"),
    ([(20, VISIT), (21, {**VISIT, "crm_lead_id": None})], "unbound_or_conflicting_referral"),
    ([(20, {**VISIT, "business_id": "foreign"})], "no_verified_referral"),
    ([(20, {**VISIT, "tenant_id": "foreign"})], "no_verified_referral"),
    ([(31, VISIT)], "no_verified_referral"),
    ([(30, VISIT)], "no_verified_referral"),
    ([(9, VISIT)], "unbound_or_conflicting_referral"),
    ([(20, {**VISIT, "partner_id": []})], "unbound_or_conflicting_referral"),
    ([(20, {**VISIT, "customer_id": {}})], "unbound_or_conflicting_referral"),
    ([(20, {**VISIT, "crm_customer_id": []})], "no_verified_referral"),
    ([(20, {**VISIT, "customer_id": "private:invalid"})], "unbound_or_conflicting_referral"),
])
def test_unallocated_referral_visits(visits, reason):
    result = report(visits)
    assert result["rows"] == []
    assert result["strict_order_count"] == 1
    assert result["unallocated_by_reason"] == {reason: 1}
    assert result["unallocated_gross_minor_by_currency"] == {"RUB": 500}
    assert result["gross_only"] is True
    assert result["profit_minor"] is None
    assert result["external_conversion_sent"] is False


@pytest.mark.parametrize(("history", "eligible"), [
    (HISTORY, True),
    (HISTORY + [(22, {**SCOPE, "step": "partner_removed", "partner_id": PARTNER["partner_id"]})], True),
    (HISTORY + [(19, {**SCOPE, "step": "partner_removed", "partner_id": PARTNER["partner_id"]})], False),
    ([(20, {**SCOPE, **PARTNER})], False),
    ([(1, {**SCOPE, **PARTNER, "tags": 1})], False),
    ([(1, {**SCOPE, **PARTNER, "name": None})], True),
    ([(1, {**SCOPE, **PARTNER, "business_id": "foreign"})], False),
    ([(1, {**SCOPE, **PARTNER, "tenant_id": "foreign"})], False),
])
def test_partner_source_is_historical_and_scoped(history, eligible):
    result = report([(20, VISIT)], history=history)
    if eligible:
        assert result["rows"][0]["captured_orders"] == 1
        assert result["rows"][0]["partner_id"] == PARTNER["partner_id"]
    else:
        assert not result["rows"]
        assert result["unallocated_by_reason"] == {"unbound_or_conflicting_referral": 1}


def test_repeat_referrals_and_invoice_cannot_inflate_capture():
    result = report([(10, VISIT), (20, VISIT), (21, VISIT)], orders=[ORDER, ORDER])
    assert result["strict_order_count"] == 1
    assert result["unallocated_by_reason"] == {}
    assert result["rows"] == [{
        "partner_id": PARTNER["partner_id"], "channel": "telegram",
        "captured_orders": 1, "current_eligible_orders": 1,
        "verified_gross_minor_by_currency": {"RUB": 500},
        "current_eligible_minor_by_currency": {"RUB": 500},
    }]
    # The returned receipt carries no order, invoice, customer, conversation or raw chat identifier.
    assert set(result["rows"][0]) == {
        "partner_id", "channel", "captured_orders", "current_eligible_orders",
        "verified_gross_minor_by_currency", "current_eligible_minor_by_currency",
    }


@pytest.mark.parametrize("conflict", [
    {"paid_minor": 700},
    {"strict_capture_verified": False},
    {"order_id": "other"},
])
def test_conflicting_invoice_read_is_never_allocated(conflict):
    result = report([(20, VISIT)], orders=[ORDER, {**ORDER, **conflict}])
    assert result["strict_order_count"] == 1
    assert result["rows"] == []
    assert result["unallocated_by_reason"] == {"conflicting_invoice": 1}
    assert result["unallocated_gross_minor_by_currency"] == {}


@pytest.mark.parametrize("proof", [
    {"strict_capture_verified": False},
    {"provider_verified": False},
    {"paid_minor": 0},
])
def test_unverified_or_empty_amount_never_counts_as_capture(proof):
    result = report([(20, VISIT)], orders=[{**ORDER, **proof}])
    assert result["strict_order_count"] == 0
    assert result["rows"] == []
    assert result["unallocated_by_reason"] == {}


def test_reversal_or_lost_eligibility_does_not_erase_historical_capture():
    result = report([(20, VISIT)], orders=[{**ORDER, "current_payment_eligible": False}])
    [row] = result["rows"]
    assert row["captured_orders"] == 1
    assert row["verified_gross_minor_by_currency"] == {"RUB": 500}
    assert row["current_eligible_orders"] == 0
    assert row["current_eligible_minor_by_currency"] == {}


@pytest.mark.parametrize("channel", ["telegram", "vk", "max", *PRIVATE_CUSTOMER_REPLY_RECIPIENTS])
def test_all_existing_verified_native_referral_channels(channel):
    account = (slack_event_account("T001", "A001", "D001") if channel == "slack"
               else "42" if channel in ("vk", "max") else "account")
    key = bookings.booking_customer_key("123", channel, account, crm_customer="c")
    lead = SimpleNamespace(lead_id="l", customer_id="c", channel=channel, created_at_ms=10)
    visit = {**VISIT, "customer_id": key}
    result = report([(20, visit)], lead=lead)
    assert result["rows"][0]["channel"] == channel
    if channel in PRIVATE_CUSTOMER_REPLY_RECIPIENTS:
        wrong_key = bookings.booking_customer_key("123", channel, account, crm_customer="foreign")
        invalid = report([(20, {**visit, "customer_id": wrong_key})], lead=lead)
        assert invalid["rows"] == []
        assert invalid["unallocated_by_reason"] == {"unbound_or_conflicting_referral": 1}
