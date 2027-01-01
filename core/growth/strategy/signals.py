from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict
from typing import Any

from config.strategic_growth_policy import DEFAULT_GROWTH_SIGNALS_POLICY, GrowthSignalsPolicy
from contracts.event_store import iter_events_strict
from contracts.product_contract import CommercialScope
from core.actions.names import ACTION_ADS_APPLY_EXECUTE_V1
from core.growth.ledger_v2 import _count_events, _day_start_ms, _event_business_id
from core.growth.today_ledger import build_today_kpi
from core.observability.errors import log_exception_throttled
from core.utils.canonical import payload_hash

from .contracts import GrowthSignalV1

log = logging.getLogger(__name__)

_SALES_EVENTS = {
    **dict.fromkeys(("lead_created@v1", "sales_lead_discovered", "sales_opportunity_discovered"), (0, None)),
    **dict.fromkeys(("sales_inbound_received", "sales_reply_received", "sales_contact_recorded"), (1, "open")),
    "sales_need_captured": (2, "open"),
    **dict.fromkeys(("sales_qualified", "sales_qualification_passed"), (3, "open")),
    "sales_offer_presented": (4, "open"),
    **dict.fromkeys(("sales_checkout_started", "payment_started"), (5, "open")),
    **dict.fromkeys(("purchase_completed@v1", "sales_won", "payment_success", "payment_succeeded"), (6, "won")),
    **dict.fromkeys(("sales_lost", "sales_declined", "sales_qualification_failed"), (-1, "lost")),
}


def _compute_retention(events: Iterable[dict[str, Any]], *, window_days: int | None = None, return_days: int | None = None, policy: GrowthSignalsPolicy = DEFAULT_GROWTH_SIGNALS_POLICY) -> float:
    """Simple retention ratio: returning / active within a window."""
    now_ms = int(time.time() * 1000)
    active_window_days = policy.retention_window_days if window_days is None else int(window_days)
    recent_window_days = policy.retention_d7_days if return_days is None else int(return_days)
    window_ms = active_window_days * 24 * 3600 * 1000
    return_ms = recent_window_days * 24 * 3600 * 1000
    active = set()
    recent = set()
    for event in events:
        try:
            uid = str(event.get("user_id") or "")
            ts = int(event.get("timestamp_ms") or 0)
        except Exception:
            continue
        if not uid:
            continue
        if now_ms - ts <= window_ms:
            active.add(uid)
        if now_ms - ts <= return_ms:
            recent.add(uid)
    if not active:
        return policy.zero_ratio
    return float(len(active & recent)) / float(len(active))


SALES_STAGES = ("discovered", "engaged", "need_known", "qualified", "offer_presented", "checkout", "won")


def pipeline_states(rows: Iterable[tuple[int, Mapping[str, Any]]], *, cohort_start: int = 0) -> dict[str, tuple[int, str, str, int, int]]:
    """One canonical lead projection: latest stage, disposition, source, time, observed-stage bitmask."""
    rows = list(rows)
    states, older = {}, {str(p.get("lead_id") or "") for ts, p in rows if ts < cohort_start and p.get("step") in ("lead_added", "lead_inbound")}
    for ts, p in rows:
        lid, step = str(p.get("lead_id") or ""), p.get("step")
        if not lid or ts < cohort_start or lid in older:
            continue
        if step in ("lead_added", "lead_inbound"):
            states.setdefault(lid, (0, "open", str(p.get("source") or "unknown"), ts, 1))
        if lid not in states:
            continue
        rank, final, source, last, mask = states[lid]
        if step == "lead_inbound" and final == "open" and rank == 0:
            rank = 1
        elif step == "lead_event" and final != "won":
            stage = p.get("stage")
            if stage == "lost":
                final = "lost"
            elif stage in SALES_STAGES and (final == "open" or stage == "won"):
                rank, final = SALES_STAGES.index(stage), "won" if stage == "won" else "open"
        elif step == "lead_reopened" and final == "lost":
            rank, final = 1, "open"
        states[lid] = (rank, final, str(p.get("source") or source) if source == "unknown" else source, max(last, ts), mask | 1 << rank)
    return states


def loss_stages(states: Collection[tuple]) -> dict[str, int]:
    return {stage: sum(rank == index and final == "lost" for rank, final, *_ in states) for index, stage in enumerate(SALES_STAGES[:-1])}


def _sales_counts(states: dict[str, tuple]) -> dict[str, int | float | None]:
    masks = [mask for *_, mask in states.values()]
    engaged_bit, qualified_bit, checkout_bit = (1 << SALES_STAGES.index(s) for s in ("engaged", "qualified", "checkout"))
    discovered, engaged = len(states), sum(bool(mask & engaged_bit) for mask in masks)
    qualified, checkout = sum(bool(mask & qualified_bit) for mask in masks), sum(bool(mask & checkout_bit) for mask in masks)
    won, lost = sum(d == "won" for _, d, *_ in states.values()), sum(d == "lost" for _, d, *_ in states.values())
    return {"discovered": discovered, "engaged": engaged, "qualified": qualified, "checkout": checkout, "won": won, "lost": lost,
            "engagement_percent": None if not discovered else round(engaged / discovered * 100.0, 1),
            "qualification_percent": None if not engaged else round(sum(mask & (engaged_bit | qualified_bit) == (engaged_bit | qualified_bit) for mask in masks) / engaged * 100.0, 1),
            "checkout_percent": None if not qualified else round(sum(mask & (qualified_bit | checkout_bit) == (qualified_bit | checkout_bit) for mask in masks) / qualified * 100.0, 1),
            "win_percent": None if not discovered else round(won / discovered * 100.0, 1)}


def _sales_funnel(event_store: Any, *, tenant_id: str, business_id: str, now_ms: int, policy: GrowthSignalsPolicy) -> dict[str, Any]:
    start_ms = now_ms - max(1, int(policy.sales_funnel_window_days)) * int(policy.day_ms)
    empty = {"schema_version": 1, "tenant_id": tenant_id, "start_ms": start_ms, "end_ms": now_ms, "total": _sales_counts({}), "by_source": [], "basis": "unavailable", "loss_stages": {}}
    if not callable(getattr(event_store, "iter_events", None)):
        return empty
    states: dict[str, tuple] = {}
    try:
        from application.business_flows.projection import flow_rows
        pipeline = [(ts, p) for ts, p in flow_rows(event_store, tenant_id=tenant_id, business_id=business_id, event_type="sales_pipeline@v1", strict=True) if ts <= now_ms]
        for event in (() if pipeline else iter_events_strict(event_store, tenant_id=tenant_id, start_ms=start_ms, end_ms=now_ms)):
            row, event_type = dict(event or {}), str((event or {}).get("event_type") or "").strip()
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            if _event_business_id(row) != business_id or (transition := _SALES_EVENTS.get(event_type)) is None:
                continue
            subject = str(payload.get("subject_id") or payload.get("customer_id") or payload.get("lead_id") or row.get("user_id") or "").strip()
            if not subject:
                continue
            source = str(payload.get("source") or payload.get("utm_source") or row.get("source") or "unknown").strip()[:100] or "unknown"
            rank, disposition, prior_source, _, _ = states.get(subject, (0, "open", source, 0, 1))
            next_rank, next_disposition = transition
            if disposition != "won":
                disposition = "lost" if next_rank < 0 else (next_disposition or disposition)
                rank = rank if next_rank < 0 else max(rank, next_rank)
            states[subject] = (rank, disposition, source if prior_source == "unknown" else prior_source, 0, (1 << (rank + 1)) - 1)
    except Exception:
        log_exception_throttled(log, key="growth_sales_funnel_projection_failed", msg="Growth sales funnel projection unavailable")
        return empty
    if pipeline:  # Never add legacy telemetry to canonical lead identities.
        states = pipeline_states(pipeline, cohort_start=start_ms)
    grouped: dict[str, dict[str, tuple]] = defaultdict(dict)
    for subject, state in states.items():
        grouped[state[2]][subject] = state
    return {**empty, "basis": "sales_pipeline" if pipeline else "legacy_telemetry", "loss_stages": loss_stages(states.values()) if pipeline else {}, "total": _sales_counts(states), "by_source": [{"source": source, "counts": _sales_counts(rows)} for source, rows in sorted(grouped.items())]}


def build_signals(event_store: Any, *, tenant_id: str, business_id: str, limit: int | None = None, policy: GrowthSignalsPolicy = DEFAULT_GROWTH_SIGNALS_POLICY) -> GrowthSignalV1:
    now_ms = int(time.time() * 1000)
    kpi = build_today_kpi(event_store, tenant_id=tenant_id, business_id=business_id)
    scan_limit = policy.event_scan_limit if limit is None else int(limit)
    events = [event for event in _latest_any_events(event_store, tenant_id=tenant_id, limit=scan_limit, policy=policy) if _event_business_id(event) == business_id]
    d1 = _compute_retention(events, window_days=policy.retention_window_days, return_days=policy.retention_d1_days, policy=policy) * policy.percentage_multiplier
    d7 = _compute_retention(events, window_days=policy.retention_window_days, return_days=policy.retention_d7_days, policy=policy) * policy.percentage_multiplier
    leads = int(kpi.leads)
    purchases = _count_events(event_store, tenant_id=tenant_id, business_id=business_id, event_type="purchase_completed@v1", start_ms=_day_start_ms(now_ms), end_ms=now_ms)
    conv = (float(purchases) / float(leads) * policy.percentage_multiplier) if leads > 0 else policy.zero_ratio
    return GrowthSignalV1(
        ts_ms=now_ms,
        tenant_id=str(tenant_id),
        leads_today=leads,
        spend_today_minor=int(kpi.spend_minor),
        revenue_today_minor=int(kpi.revenue_minor),
        profit_today_minor=int(kpi.profit_minor),
        retention_d1_pct=float(round(d1, 2)), retention_d7_pct=float(round(d7, 2)),
        conversion_lead_to_purchase_pct=float(round(conv, 2)),
        top_channels=tuple(_top_channels(events, top_n=policy.top_channels_limit)), notes=tuple(_notes(events)),
        sales_funnel=_sales_funnel(event_store, tenant_id=str(tenant_id), business_id=str(business_id), now_ms=now_ms, policy=policy),
    )


def _latest_any_events(event_store: Any, *, tenant_id: str, limit: int, policy: GrowthSignalsPolicy = DEFAULT_GROWTH_SIGNALS_POLICY) -> Iterable[dict[str, Any]]:
    latest = getattr(event_store, "latest_events", None)
    if callable(latest):
        try:
            res = latest(tenant_id=tenant_id, event_types=None, limit=int(limit))
            if res:
                yield from res
                return
        except Exception:
            log_exception_throttled(log, key="growth_signals_latest_events_failed", msg="Growth latest events unavailable; using scoped fallback")
    for event_type in policy.common_event_types:
        yield from _latest_events(
            event_store,
            tenant_id=tenant_id,
            event_type=event_type,
            limit=max(policy.fallback_event_limit_floor, int(limit // policy.fallback_event_limit_divisor)),
        )


def _latest_events(event_store: Any, *, tenant_id: str, event_type: str, limit: int) -> Iterable[dict[str, Any]]:
    latest = getattr(event_store, "latest_events", None)
    if callable(latest):
        try:
            yield from latest(tenant_id=tenant_id, event_types=(event_type,), limit=int(limit)) or []
        except Exception:
            return


def _top_channels(events: Iterable[dict[str, Any]], *, top_n: int) -> Iterable[str]:
    counts: dict[str, int] = {}
    for event in events:
        try:
            payload = dict(event.get("payload") or {})
        except Exception:
            payload = {}
        channel = str(payload.get("channel") or payload.get("utm_source") or payload.get("source") or "").strip().lower()
        if channel:
            counts[channel] = counts.get(channel, 0) + 1
    items = sorted(counts.items(), key=lambda item: item[1], reverse=True)[: int(top_n)]
    for channel, _count_value in items:
        yield channel


def _notes(events: Iterable[dict[str, Any]]) -> Iterable[str]:
    for event_type, desired, note in ((ACTION_ADS_APPLY_EXECUTE_V1, True, "ads_apply_used"), ("purchase_completed@v1", False, "no_purchases_recent"),
                                      ("lead_created@v1", False, "no_leads_recent"), ("telegram_message_in@v1", True, "telegram_active")):
        if bool(_count(events, event_type)) is desired:
            yield note


def _count(events: Iterable[dict[str, Any]], event_type: str) -> int:
    return sum(str(event.get("event_type") or "") == event_type for event in events)


FUNNEL_STAGES = ("impression_to_click", "click_to_bot_start", "bot_start_to_lead", "lead_to_qualification",
                 "qualification_to_order", "order_to_payment", "payment_to_repeat")


def mature_funnel_loss(history, orders, *, now_ms, proof_available, scope):
    """Nested distinct-lead cohort: observed transitions within 30 days, not causal losses."""
    horizon = 30 * 86_400_000
    start, end = now_ms - 3*horizon, now_ms - horizon
    cohort, qualified, ordered, captured, unknown, unknown_order = {}, {}, {}, {}, set(), set()
    diagnostics = Counter()
    for lead, _, (birth, stages) in history:
        if (lead.tenant_id, lead.business_id) != (scope["tenant_id"], scope["business_id"]) or not all((lead.customer_id, lead.conversation_id, lead.channel)):
            continue
        at, lid = lead.created_at_ms, lead.lead_id
        if not (at > 0 and start <= at <= end):
            continue
        if not birth or not at <= birth[1] <= at + horizon:
            diagnostics["creation_evidence_unavailable"] += 1
            continue
        cohort[lid] = (lead, birth)
        eligible = [(fid, recorded) for fid, recorded in stages if birth[1] <= recorded <= at+horizon]
        if eligible:
            qualified[lid] = min(eligible, key=lambda x: (x[1], x[0]))
    invoice_counts = Counter(o["invoice_id"] for o in orders)
    for o in orders:
        lid = o["lead_id"]
        if lid not in cohort or o["customer_id"] != cohort[lid][0].customer_id:
            continue
        lead, _ = cohort[lid]
        at = o["order_created_at_ms"]
        if type(at) is not int or not lead.created_at_ms <= at <= lead.created_at_ms+horizon:
            continue
        if lid not in qualified or not qualified[lid][1] < at:
            diagnostics["order_without_prior_qualification"] += 1
            continue
        if invoice_counts[o["invoice_id"]] != 1:
            diagnostics["ambiguous_invoice_binding"] += 1
            unknown_order.add(lid)
            continue
        ordered.setdefault(lid, set()).add("order:" + o["order_id"])
        observed = o.get("payment_proof_observed_at_ms")
        if proof_available and o["strict_capture_verified"] is True and type(observed) is int and at <= observed <= lead.created_at_ms+horizon:
            known = o.get("payment_proof_known_at_ms")
            captured.setdefault(lid, {})["invoice:" + o["invoice_id"]] = (at, known if type(known) is int and observed <= known <= lead.created_at_ms+horizon else None, o["order_id"])
        elif (not proof_available or o.get("payment_readiness_reason") in {"offering_payment_and_fulfilment_authority_unconfigured", "payment_authority_unconfigured"}
              or (o["strict_capture_verified"] is True and (type(observed) is not int or not at <= observed <= now_ms))
              or (o["paid_minor"] > 0 and not o["strict_capture_verified"])):
            unknown.add(lid)
    repeat = {}
    for lid, receipts in captured.items():
        first = min((value for value in receipts.values() if value[1] is not None), key=lambda value: value[1], default=None)
        if first and (refs := {ref for ref, (at, known, oid) in receipts.items() if known is not None and at > first[1] and oid != first[2]}):
            repeat[lid] = refs
    repeat_unknown = (unknown | unknown_order | {lid for lid, receipts in captured.items() if any(value[1] is None for value in receipts.values())}) & (captured.keys() - repeat.keys())
    unknown -= captured.keys()
    unknown_order -= ordered.keys()
    sources = (None, None, None, {lid: {"lead_fact:"+birth[0]} for lid, (_,birth) in cohort.items()},
               {lid: {"lead_fact:"+fact} for lid,(fact,_) in qualified.items()}, ordered, captured, repeat)
    def row(stage, prev, cur, missing, reason):
        gap = prev.keys() - cur.keys() if prev is not None else set()
        refs = sorted({ref for values in (*prev.values(), *cur.values()) for ref in values}) if prev is not None else []
        return {"stage_id": stage, "previous_stage_count": None if prev is None else len(prev), "current_stage_count": None if prev is None else len(cur),
                "unknown_count": missing, "observed_loss_rate": round(len(gap)/len(prev),4) if prev and not missing else None,
                "potential_causes": [reason] if gap or prev is None else [], "evidence_refs": refs[:40], "evidence_ref_count": len(refs),
                "review_lead_ids": sorted(gap)[:20], "review_only": True}
    reasons = ("exact_stage_binding_unavailable",)*3 + ("qualification_not_recorded", "ambiguous_invoice_binding" if unknown_order else "prior_qualified_order_not_recorded",
               "capture_proof_unavailable" if unknown else "capture_not_recorded_in_window", "capture_proof_unavailable" if repeat_unknown else "repeat_capture_not_recorded_in_window")
    rows = [row(*args) for args in zip(FUNNEL_STAGES, sources[:-1], sources[1:], (None, None, None, 0, len(unknown_order), len(unknown), len(repeat_unknown)), reasons, strict=True)]
    measurable = [r for r in rows if r["observed_loss_rate"] is not None and r["previous_stage_count"] > r["current_stage_count"]]
    priority = max(measurable, key=lambda r: r["previous_stage_count"]-r["current_stage_count"])["stage_id"] if measurable else None
    fingerprint = payload_hash({**scope, "horizon_days":30, "leads": sorted((lid, lead.created_at_ms, lead.customer_id, lead.conversation_id, lead.channel, birth) for lid,(lead,birth) in cohort.items()),
        "qualified":sorted(qualified.items()), "excluded_creations":diagnostics.get("creation_evidence_unavailable",0)})
    return {"scope": asdict(CommercialScope(scope["tenant_id"], scope["business_id"], "BUSINESS")), "basis":"canonical_mature_lead_30d", "horizon_days":30, "qualification_fingerprint":fingerprint,
            "cohort_start_ms":start, "cohort_end_ms":end, "observed_at_ms":now_ms, "causality_proven":False,
            "outreach_authorized":False, "diagnostic_counts":dict(diagnostics), "primary_review_stage":priority, "stages":rows}
