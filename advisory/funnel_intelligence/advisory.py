from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from core.actions.names import ACTION_CREATE_EXPERIMENT_V1
from core.utils.canonical import payload_hash

from .contracts import (
    CommercialEvidence,
    DerivedConversationStage,
    FollowupConstraintAssessment,
    FollowupConstraintContext,
    IngressAssessment,
    IngressClassification,
    OfferEvidenceAssessment,
    ScopedInboundEvidence,
    VerifiedOfferEvidence,
)
from .source_order import source_order_is_newer


def assess_inbound_evidence(
    envelope: ScopedInboundEvidence,
    *,
    seen_dedupe_keys=(),
    latest_source_order_key: str | None = None,
) -> IngressAssessment:
    """Classify inbound evidence without ingesting or persisting it."""

    scoped = {tuple(value) for value in seen_dedupe_keys}
    if envelope.dedupe_key in scoped:
        return IngressAssessment(IngressClassification.DUPLICATE, "duplicate_scoped_provider_event")
    if latest_source_order_key is not None and not source_order_is_newer(
        envelope.source_order_key, latest_source_order_key
    ):
        return IngressAssessment(IngressClassification.STALE, "stale_source_order")
    return IngressAssessment(IngressClassification.NEW, "new_evidence")


def derive_conversation_stage(evidence: CommercialEvidence) -> DerivedConversationStage:
    """Derive a projection from canonical evidence; never own conversation state."""

    if evidence.payment_confirmed:
        return DerivedConversationStage.WON
    if evidence.declined:
        return DerivedConversationStage.LOST
    if evidence.checkout_created:
        return DerivedConversationStage.CHECKOUT
    if evidence.offer_presented:
        return DerivedConversationStage.OFFER_PRESENTED
    if evidence.qualified:
        return DerivedConversationStage.QUALIFIED
    if evidence.need_captured:
        return DerivedConversationStage.NEED_KNOWN
    if evidence.inbound_seen or evidence.contact_seen:
        return DerivedConversationStage.ENGAGED
    return DerivedConversationStage.DISCOVERED


def buyer_qualification_history(leads, orders, *, now_ms: int, proof_available: bool, scope: dict | None = None) -> dict:
    """Time-split 30-day lead capture baseline; not an individual propensity or causal result."""
    horizon = 30 * 86_400_000
    by_lead = {lead.lead_id: lead for lead in leads if lead.customer_id and lead.conversation_id and lead.channel}
    paid, unknown = set(), set()
    for order in orders:
        lead = by_lead.get(order["lead_id"])
        if lead is None or order["customer_id"] != lead.customer_id:
            continue
        observed = order.get("payment_proof_observed_at_ms")
        if order["provider_verified"] is True and type(observed) is int and lead.created_at_ms <= observed <= now_ms:
            if observed <= lead.created_at_ms + horizon:
                paid.add(lead.lead_id)
        elif order["paid_minor"] > 0:  # no confirmed timestamp; do not turn manual money into a negative label
            unknown.add(lead.lead_id)
    results, proposals = [], []
    for channel in sorted({lead.channel for lead in by_lead.values()}):
        groups = [{lead.lead_id for lead in by_lead.values() if lead.channel == channel and lead.created_at_ms > 0
                   and start <= lead.created_at_ms < end} for start, end in ((now_ms-3*horizon, now_ms-2*horizon), (now_ms-2*horizon, now_ms-horizon))]
        (train, test) = groups
        a, b = (len(train & paid), len(test & paid))
        calibrated = bool(proof_available and len(train) >= 20 and len(test) >= 10 and a and b
                          and not ((train | test) & (unknown-paid)) and abs(a/len(train)-b/len(test)) <= 0.20)
        results.append({"channel": channel, "older_leads": len(train), "older_captures": a, "recent_leads": len(test),
                        "recent_captures": b, "unverified_money_leads": len((train | test) & (unknown-paid)),
                        "historical_capture_rate": round(b/len(test), 4) if calibrated else None})
        if calibrated and scope:
            evidence = payload_hash({**scope, "channel": channel, "older": sorted(train), "recent": sorted(test),
                                     "older_paid": sorted(train & paid), "recent_paid": sorted(test & paid)})
            proposals.append({"channel": channel, "status": "blocked_before_execution", "action_type": ACTION_CREATE_EXPERIMENT_V1,
                              "blocking_reasons": ["measurement_assignment_unverified", "owner_decision_authority_required"],
                              "payload": {**scope, "experiment_id": "exp_" + evidence[:32], "name": "Проверка квалификации обращений",
                                  "hypothesis": "Уточнение потребности в ответ на входящее обращение может изменить частоту подтверждённых оплат.",
                                  "subject_key": "lead", "audience_key": channel, "primary_metric": "canonical_lead_verified_capture_30d",
                                  "variants": [{"name": "Текущий сценарий", "role": "control", "traffic_share": 0.5},
                                               {"name": "Уточнение потребности", "role": "treatment", "traffic_share": 0.5}],
                                  "minimum_sample_size": 100, "duration_days": 60, "overlap_keys": ["lead_qualification:" + channel],
                                  "metadata": {"historical_cohort_fingerprint": evidence, "sample_basis": "operational_floor_not_power_calculation"}}})
    return {"basis": "canonical_lead_verified_capture_30d", "horizon_days": 30, "proof_available": proof_available,
            "channels": results, "experiment_proposals": proposals}


def assess_offer_evidence(
    offer: VerifiedOfferEvidence | None,
    *,
    required_revision: int | None = None,
    require_price: bool = False,
) -> OfferEvidenceAssessment:
    reasons: list[str] = []
    if offer is None:
        return OfferEvidenceAssessment(False, ("verified_offer_missing",))
    if not offer.sellable:
        reasons.append("offer_not_sellable")
    if required_revision is not None and offer.revision != int(required_revision):
        reasons.append("offer_revision_stale")
    if require_price and not offer.has_verified_price:
        reasons.append("verified_price_missing")
    return OfferEvidenceAssessment(not reasons, tuple(reasons))


def _quiet_hours_defer_until(
    when: datetime,
    timezone_name: str,
    *,
    start: time,
    end: time,
) -> datetime | None:
    zone = ZoneInfo(timezone_name)
    local = when.astimezone(zone)
    local_time = local.timetz().replace(tzinfo=None)
    if start == end:
        return None
    if start < end:
        if not start <= local_time < end:
            return None
        target_date = local.date()
    else:
        if end <= local_time < start:
            return None
        target_date = local.date() + timedelta(days=1 if local_time >= start else 0)
    target = datetime.combine(target_date, end, tzinfo=zone)
    return target.astimezone(when.tzinfo)


def assess_followup_constraints(
    context: FollowupConstraintContext,
    *,
    now: datetime | None = None,
    timezone_name: str | None = None,
    quiet_start: time = time(21),
    quiet_end: time = time(9),
) -> FollowupConstraintAssessment:
    """Return blocking evidence for canonical Policy/ActionIntent owners.

    This function does not authorize dispatch and deliberately has no provider,
    queue, DurableTask or persistence dependency.
    """

    reasons: list[str] = []
    terminal_checks = (
        (context.replied, "reply"),
        (context.booked, "booking"),
        (context.paid, "payment"),
        (context.opted_out, "opt_out"),
        (context.lead_closed, "lead_closed"),
        (not context.contact_allowed, "contact_forbidden"),
        (not context.channel_available, "channel_unavailable"),
        (context.sent_in_sequence >= context.max_sequence, "sequence_frequency_cap"),
        (context.sent_24h >= context.max_24h, "daily_frequency_cap"),
        (context.sent_7d >= context.max_7d, "weekly_frequency_cap"),
        (context.fatigue >= 0.8, "fatigue_cap"),
    )
    reasons.extend(reason for blocked, reason in terminal_checks if blocked)

    defer_until: datetime | None = None
    if now is not None:
        if context.last_sent_at is not None and now - context.last_sent_at < context.minimum_gap:
            reasons.append("minimum_gap")
            defer_until = context.last_sent_at + context.minimum_gap
        if context.channel_last_sent_at is not None and now - context.channel_last_sent_at < context.channel_minimum_gap:
            reasons.append("channel_minimum_gap")
            channel_defer = context.channel_last_sent_at + context.channel_minimum_gap
            if defer_until is None or channel_defer > defer_until:
                defer_until = channel_defer
        if timezone_name:
            quiet_defer = _quiet_hours_defer_until(
                now,
                timezone_name,
                start=quiet_start,
                end=quiet_end,
            )
            if quiet_defer is not None:
                reasons.append("quiet_hours")
                if defer_until is None or quiet_defer > defer_until:
                    defer_until = quiet_defer

    return FollowupConstraintAssessment(bool(reasons), tuple(dict.fromkeys(reasons)), defer_until)
