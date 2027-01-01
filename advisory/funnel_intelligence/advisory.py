from __future__ import annotations

from collections import Counter
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from core.actions.names import ACTION_CREATE_EXPERIMENT_V1
from core.experiments.evaluators.live_canary_statistics import wilson_interval
from core.growth.strategy.signals import FUNNEL_STAGES as FUNNEL_STAGES
from core.growth.strategy.signals import mature_funnel_loss as mature_funnel_loss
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


def _cohort_evidence(history, known_births, orders, windows, *, now_ms):
    """Shared chronological label owner for descriptive cohorts, proposals and purged validation."""
    day = 86_400_000
    horizon = 30 * day
    entries = [(lead, birth, group) for lead, _, (birth, _) in history for group, (start, end) in enumerate(windows)
               if lead.created_at_ms > 0 and start <= lead.created_at_ms < end]
    rows = {lead.lead_id: (lead, birth, group) for lead, birth, group in entries}
    customers, conversations, identities = (Counter(getattr(lead, field) for lead, _, _ in entries)
                                            for field in ("customer_id", "conversation_id", "lead_id"))
    duplicate = {lead.lead_id for lead, _, _ in entries if customers[lead.customer_id] > 1 or conversations[lead.conversation_id] > 1 or identities[lead.lead_id] > 1}
    missing = {lead.lead_id for lead, birth, group in entries if not all((lead.customer_id, lead.conversation_id, lead.channel, birth))
               or birth[0] not in known_births or not lead.created_at_ms <= birth[1] <= lead.created_at_ms+day or birth[1] >= windows[group][1]}
    paid, ambiguous, captures = set(), set(), {}
    invoices = Counter(order.get("invoice_id") for order in orders)
    for order in orders:
        lid = order.get("lead_id")
        if lid not in rows:
            continue
        lead, birth, _ = rows[lid]
        at, cutoff = order.get("order_created_at_ms"), lead.created_at_ms+horizon
        if type(at) is int and at > cutoff:
            continue
        observed, known = order.get("payment_proof_observed_at_ms"), order.get("payment_proof_known_at_ms")
        if (order.get("customer_id") != lead.customer_id or not order.get("invoice_id") or invoices[order.get("invoice_id")] != 1
                or type(at) is not int or at < (birth[1] if birth else lead.created_at_ms)):
            ambiguous.add(lid)
        elif order.get("provider_verified") is True:
            if type(observed) is not int or type(known) is not int or not at <= observed <= known <= now_ms or known > cutoff or type(order.get("paid_minor")) is not int or order["paid_minor"] <= 0:
                ambiguous.add(lid)
            else:
                paid.add(lid)
                captures.setdefault(lid, []).append((order["invoice_id"], at, observed, known))
        elif type(order.get("paid_minor")) is not int or order["paid_minor"] != 0 or order.get("payment_readiness_reason") in {
                "offering_payment_and_fulfilment_authority_unconfigured", "payment_authority_unconfigured", "invoice_recovery_required"}:
            ambiguous.add(lid)
    return entries, paid - ambiguous - missing - duplicate, ambiguous, missing, duplicate, captures


def _group_calibration(calibration_history, orders, *, now_ms, proof_available, scope):
    """Purged chronological constant-group backtest, never an individual score."""
    day = 86_400_000
    horizon = 30 * day
    windows = ((now_ms-4*horizon, now_ms-3*horizon), (now_ms-2*horizon, now_ms-horizon))
    output = {"basis": "purged_group_verified_capture_30d", "windows_ms": [list(w) for w in windows],
              "observed_at_ms": now_ms, "horizon_days": 30, "train_min": 100, "holdout_min": 50, "class_min": 10,
              "max_calibration_gap": 0.1, "max_interval_width": 0.2, "max_creation_delay_ms": day,
              "individual_prediction": False, "outreach_authorized": False, "causality_proven": False, "prospective_validation": False, "channels": []}
    if calibration_history is None or not scope:
        return {**output, "unavailable_reason": "creation_history_unavailable"}
    history, known_births = calibration_history
    if any((lead.tenant_id, lead.business_id) != (scope["tenant_id"], scope["business_id"]) for lead, _, _ in history):
        return {**output, "unavailable_reason": "scope_unverified"}
    entries, paid, ambiguous, missing, duplicate, _ = _cohort_evidence(history, known_births, orders, windows, now_ms=now_ms)
    for channel in sorted({lead.channel for lead, _, _ in entries if lead.channel}):
        groups = [{lead.lead_id for lead, _, i in entries if i == group and lead.channel == channel} for group in range(2)]
        train, holdout = (len(g) for g in groups)
        a, b = (len(g & paid) for g in groups)
        cohort = groups[0] | groups[1]
        reasons = [reason for blocked, reason in ((not proof_available, "payment_proof_unavailable"),
            (bool(cohort & missing) or any(not lead.channel for lead, _, _ in entries), "creation_evidence_unavailable"),
            (bool(cohort & duplicate), "duplicate_customer_or_lead"), (bool(cohort & ambiguous), "ambiguous_capture_evidence"),
            (train < output["train_min"] or holdout < output["holdout_min"], "sample_too_small"), (min(a, train-a, b, holdout-b) < output["class_min"], "class_balance_insufficient")) if blocked]
        p = q = brier = gap = interval = None
        if not reasons:
            p, q = a/train, b/holdout
            lower, upper = wilson_interval(b, holdout)
            interval = [round(lower, 4), round(upper, 4)]
            brier, gap = q*(1-p)**2 + (1-q)*p*p, abs(p-q)
            if gap > output["max_calibration_gap"] or upper-lower > output["max_interval_width"] or not lower <= p <= upper:
                reasons.append("calibration_unstable")
        output["channels"].append({"channel": channel, "train_leads": train, "train_captures": a,
            "holdout_leads": holdout, "holdout_captures": b, "status": "abstain" if reasons else "ready_for_group_validation",
            "reasons": reasons, "training_rate": p, "holdout_rate": q, "brier": brier, "calibration_gap": gap,
            "holdout_wilson_95": interval, "group_reference_rate": None if reasons else p})
    return {**output, "unavailable_reason": None}


def buyer_qualification_history(leads, orders, *, now_ms: int, proof_available: bool, scope: dict | None = None, calibration_history=None) -> dict:
    """Time-split 30-day lead capture baseline; not an individual propensity or causal result."""
    orders = tuple(orders)
    horizon = 30 * 86_400_000
    windows = ((now_ms-3*horizon, now_ms-2*horizon), (now_ms-2*horizon, now_ms-horizon))
    history, known = calibration_history if calibration_history is not None else ([(lead, None, (None, ())) for lead in leads], set())
    if not scope or any((lead.tenant_id, lead.business_id) != (scope["tenant_id"], scope["business_id"]) for lead, _, _ in history):
        history, known = [], set()
    entries, paid, ambiguous, missing, duplicate, captures = _cohort_evidence(history, known, orders, windows, now_ms=now_ms)
    unknown = ambiguous | missing | duplicate
    results, proposals = [], []
    for channel in sorted({lead.channel for lead, _, _ in entries if lead.channel}):
        groups = [{lead.lead_id for lead, _, i in entries if i == group and lead.channel == channel} for group in range(2)]
        (train, test) = groups
        a, b = (len(train & paid), len(test & paid))
        calibrated = bool(proof_available and len(train) >= 20 and len(test) >= 10 and a and b
                          and not ((train | test) & unknown) and all(lead.channel for lead, _, _ in entries) and abs(a/len(train)-b/len(test)) <= 0.20)
        results.append({"channel": channel, "older_leads": len(train), "older_captures": a, "recent_leads": len(test),
                        "recent_captures": b, "unverified_money_leads": len((train | test) & unknown),
                        "historical_capture_rate": round(b/len(test), 4) if calibrated else None})
        if calibrated and scope:
            evidence = payload_hash({**scope, "channel": channel, "older": sorted(train), "recent": sorted(test),
                                     "creation_proofs": sorted((lead.lead_id, lead.created_at_ms, lead.customer_id, lead.conversation_id, birth) for lead, birth, _ in entries if lead.lead_id in train | test),
                                     "capture_proofs": sorted((lid, sorted(captures[lid])) for lid in (train | test) & paid)})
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
            "channels": results, "experiment_proposals": proposals,
            "calibration_readiness": _group_calibration(calibration_history, orders, now_ms=now_ms, proof_available=proof_available, scope=scope)}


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
