from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from advisory.funnel_intelligence import (
    CommercialEvidence,
    DerivedConversationStage,
    FollowupConstraintContext,
    ScopedInboundEvidence,
    VerifiedOfferEvidence,
    assess_followup_constraints,
    assess_inbound_evidence,
    assess_offer_evidence,
    derive_conversation_stage,
)
from advisory.funnel_intelligence.source_order import compare_source_order


def _inbound(**changes):
    values = {
        "tenant_id": "tenant-a",
        "subject_id": "person-1",
        "channel": "telegram",
        "provider_event_id": "event-10",
        "source_order_key": "10",
        "text": "Interested in the offer",
    }
    values.update(changes)
    return ScopedInboundEvidence(**values)


def test_numeric_provider_order_is_not_lexicographic() -> None:
    assert compare_source_order("10", "9") > 0
    assert compare_source_order("010", "10") == 0


def test_dedupe_scope_includes_tenant_channel_and_subject() -> None:
    event = _inbound()
    seen = {event.dedupe_key}
    assert not assess_inbound_evidence(event, seen_dedupe_keys=seen).usable_as_new_evidence
    other_tenant = _inbound(tenant_id="tenant-b")
    assert assess_inbound_evidence(other_tenant, seen_dedupe_keys=seen).usable_as_new_evidence


def test_stale_provider_order_is_rejected_as_new_evidence() -> None:
    result = assess_inbound_evidence(_inbound(source_order_key="9"), latest_source_order_key="10")
    assert not result.usable_as_new_evidence
    assert result.reason == "stale_source_order"


def test_checkout_request_does_not_project_checkout() -> None:
    evidence = CommercialEvidence(inbound_seen=True, checkout_requested=True)
    assert derive_conversation_stage(evidence) is DerivedConversationStage.ENGAGED
    assert derive_conversation_stage(CommercialEvidence(checkout_created=True)) is DerivedConversationStage.CHECKOUT


def test_payment_and_decline_are_terminal_projection_evidence() -> None:
    assert derive_conversation_stage(CommercialEvidence(payment_confirmed=True)) is DerivedConversationStage.WON
    assert derive_conversation_stage(CommercialEvidence(declined=True)) is DerivedConversationStage.LOST


def test_offer_price_and_revision_fail_closed() -> None:
    offer = VerifiedOfferEvidence("o-1", "Plan", True, revision=2)
    result = assess_offer_evidence(offer, required_revision=1, require_price=True)
    assert not result.usable
    assert result.reasons == ("offer_revision_stale", "verified_price_missing")


def test_valid_verified_offer_is_advisory_usable() -> None:
    offer = VerifiedOfferEvidence("o-1", "Plan", True, amount_minor=9900, currency="rub", revision=3)
    result = assess_offer_evidence(offer, required_revision=3, require_price=True)
    assert result.usable
    assert result.reasons == ()
    assert offer.currency == "RUB"


def test_followup_constraints_block_terminal_and_frequency_conditions() -> None:
    result = assess_followup_constraints(
        FollowupConstraintContext(paid=True, sent_24h=3, max_24h=3)
    )
    assert result.blocked
    assert "payment" in result.reasons
    assert "daily_frequency_cap" in result.reasons


def test_followup_constraints_compute_latest_defer_and_quiet_hours() -> None:
    now = datetime(2026, 10, 5, 22, 30, tzinfo=UTC)
    result = assess_followup_constraints(
        FollowupConstraintContext(
            last_sent_at=now - timedelta(minutes=10),
            minimum_gap=timedelta(hours=2),
        ),
        now=now,
        timezone_name="UTC",
    )
    assert result.blocked
    assert "minimum_gap" in result.reasons
    assert "quiet_hours" in result.reasons
    assert result.defer_until == datetime(2026, 10, 6, 9, 0, tzinfo=UTC)


def test_invalid_partial_price_is_rejected() -> None:
    with pytest.raises(ValueError, match="price requires amount and currency together"):
        VerifiedOfferEvidence("o-1", "Plan", True, amount_minor=100)


def test_qualification_requires_two_mature_cohorts_and_exact_verified_payment_proof():
    from advisory.funnel_intelligence.advisory import buyer_qualification_history
    from contracts.lead import Lead

    day, now = 86_400_000, 1_800_000_000_000
    def lead(index, age, channel="vk"):
        return Lead(lead_id=str(index), tenant_id="t", business_id="b", channel=channel,
                    customer_id=f"customer-{index}", conversation_id=f"chat-{index}",
                    status="won", created_at_ms=now-age*day, updated_at_ms=now)
    def capture(item, age, **override):
        return {"lead_id": item.lead_id, "customer_id": item.customer_id, "provider_verified": True,
                "invoice_id": f"invoice-{item.lead_id}-{age}", "order_created_at_ms": item.created_at_ms+day,
                "paid_minor": 100, "payment_proof_observed_at_ms": now-age*day, "payment_proof_known_at_ms": now-age*day+1, **override}
    older = [lead(i, 75) for i in range(20)]
    recent = [lead(i, 45) for i in range(20, 30)]
    fresh, other, old = lead(31, 5), lead(32, 45, "telegram"), lead(33, 100)
    leads = older + recent + [fresh, other, old]
    orders = [capture(older[0], 65), capture(older[0], 60), capture(recent[0], 25),
              capture(older[1], 40, order_created_at_ms=now-41*day),  # later order outside the cohort horizon
              capture(fresh, 3), capture(old, 80)]
    history = [(item, None, (("birth-"+item.lead_id, item.created_at_ms), ())) for item in leads]
    known = {birth[0] for _, _, (birth, _) in history}
    def report(extra=(), proof=True):
        return buyer_qualification_history(leads, orders + list(extra), now_ms=now, proof_available=proof,
            scope={"tenant_id":"t","business_id":"b"}, calibration_history=(history,known))
    def row(extra=(), proof=True):
        return next(x for x in report(extra,proof)["channels"] if x["channel"] == "vk")
    assert row() == {"channel": "vk", "older_leads": 20, "older_captures": 1,
                     "recent_leads": 10, "recent_captures": 1, "unverified_money_leads": 0,
                     "historical_capture_rate": 0.1}
    assert row(proof=False)["historical_capture_rate"] is None
    manual = capture(recent[2], 25, provider_verified=False)
    assert row([manual])["unverified_money_leads"] == 1
    assert row([manual])["historical_capture_rate"] is None
    assert row([capture(recent[1], 25, customer_id="foreign")])["historical_capture_rate"] is None
    assert row([capture(recent[2], -1)])["historical_capture_rate"] is None  # future evidence
    assert row([capture(recent[2], 60)])["historical_capture_rate"] is None  # before lead creation
    assert row([capture(item, 25) for item in recent[2:]])["historical_capture_rate"] is None  # unstable later cohort
    assert next(x for x in report()["channels"] if x["channel"] == "telegram")["historical_capture_rate"] is None
