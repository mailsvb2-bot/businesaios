"""Exact promotion outcome attribution (port of donor promotion_attribution).

Pure over timestamped ``bookings@v1`` / ``sales_pipeline@v1`` facts: ``(occurred_at_iso, payload)``.
No cross-campaign credit: ``won`` needs a booked promotion event for that campaign, a lead
of the same customer (same offering when both sides record one) and a ``won`` transition at or
after that booking, inside the reporting window. Source maps keep the exact public token.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows.customer_timeline_sources import parse_timestamp

CANON_PROMOTION_ATTRIBUTION = True
Row = tuple[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class PromotionAttribution:
    leads: dict[str, frozenset[str]]
    bookings: dict[str, frozenset[str]]
    won: dict[str, frozenset[str]]
    source_leads: dict[str, frozenset[str]] = field(default_factory=dict)
    source_bookings: dict[str, frozenset[str]] = field(default_factory=dict)
    source_won: dict[str, frozenset[str]] = field(default_factory=dict)


def event_window(date_from: str, date_to: str, *, zone: ZoneInfo) -> tuple[datetime, datetime]:
    try:
        start_d, end_d = date.fromisoformat(date_from), date.fromisoformat(date_to)
    except ValueError as exc:
        raise ValueError("analytics dates must use YYYY-MM-DD") from exc
    if start_d > end_d:
        raise ValueError("analytics date_from must not be after date_to")
    start = datetime.combine(start_d, time.min, tzinfo=zone).astimezone(UTC)
    return start, datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)


def _freeze(d: dict[str, set[str]]) -> dict[str, frozenset[str]]:
    return {k: frozenset(v) for k, v in d.items()}


def attribute(booking_rows: Iterable[Row], sales_rows: Iterable[Row], *, campaign_ids: set[str],
              start: datetime, until: datetime) -> PromotionAttribution:
    if not campaign_ids:
        return PromotionAttribution({}, {}, {})
    tokens: dict[str, str] = {}
    offering: dict[str, str] = {}
    touches: list[tuple[datetime, str, str, str, str]] = []  # at, kind, campaign, customer, token
    for at_raw, p in booking_rows:
        step, cid = p.get("step"), str(p.get("promotion_id") or "")
        if step == "promotion_saved" and cid:
            tokens.setdefault(cid, str(p.get("source_token") or ""))
            if p.get("offering_id"):
                offering[cid] = str(p["offering_id"])
        elif step in ("promotion_opened", "booked") and cid:
            at = parse_timestamp(at_raw, field="occurred_at")
            if start <= at < until:
                tok = str(p.get("source_token") or "") or tokens.get(cid, "")
                touches.append((at, "opened" if step == "promotion_opened" else "booked", cid,
                                str(p.get("customer_id") or ""), tok))
    lead_customer: dict[str, str] = {}
    lead_offering: dict[str, str] = {}
    wins: list[tuple[datetime, str]] = []  # at, lead
    for at_raw, p in sales_rows:
        lid = str(p.get("lead_id") or "")
        if p.get("step") == "lead_inbound" and lid:
            lead_customer.setdefault(lid, str(p.get("customer_id") or ""))
            if p.get("offering_id"):
                lead_offering.setdefault(lid, str(p["offering_id"]))
        elif p.get("step") == "lead_event" and p.get("stage") == "won" and lid:
            wins.append((parse_timestamp(at_raw, field="occurred_at"), lid))
    sets: dict[str, dict[str, set[str]]] = {k: defaultdict(set) for k in ("l", "b", "w", "sl", "sb", "sw")}
    for at, kind, cid, cust, tok in touches:
        if cid not in campaign_ids:
            continue
        sets["l" if kind == "opened" else "b"][cid].add(cust)
        if kind == "booked":  # donor records an opened touch for every promoted booking
            sets["l"][cid].add(cust)
        if tok:
            sets["sl"][tok].add(cust)
            if kind == "booked":
                sets["sb"][tok].add(cust)
        if kind != "booked":
            continue
        for won_at, lid in wins:
            off_ok = not (offering.get(cid) and lead_offering.get(lid)) or offering[cid] == lead_offering[lid]
            if lead_customer.get(lid) == cust and off_ok and at <= won_at < until:
                sets["w"][cid].add(cust)
                if tok:
                    sets["sw"][tok].add(cust)
    return PromotionAttribution(*(_freeze(sets[k]) for k in ("l", "b", "w", "sl", "sb", "sw")))


VARIANT, SHARED, UNAVAILABLE = "variant", "shared_campaign", "unavailable"


def outcomes(trial: Mapping[str, Any], att: PromotionAttribution) -> dict[str, Any]:
    """Results per variant; a campaign shared by several variants is reported once and never split or duplicated."""
    arms = list(trial.get("arms") or ())
    uses = Counter(a.get("promotion_campaign_id") for a in arms if a.get("promotion_campaign_id"))
    kinds = ("leads", "bookings", "won")
    variants = []
    for arm in arms:
        cid, token = arm.get("promotion_campaign_id"), arm.get("promotion_source_token")
        scope = UNAVAILABLE if not cid else VARIANT if token or uses[cid] == 1 else SHARED
        numbers = {k: len(getattr(att, f"source_{k}" if token else k).get(token or cid, ())) if scope == VARIANT else 0 for k in kinds}
        variants.append({**arm, "scope": scope, **numbers})
    shared = [{"promotion_campaign_id": c, "variant_ids": tuple(a.get("variant_id") for a in arms if a.get("promotion_campaign_id") == c),
               **{k: len(getattr(att, k).get(c, ())) for k in kinds}} for c in sorted(c for c, n in uses.items() if n > 1)]
    return {"variants": tuple(variants), "shared_campaigns": tuple(shared),
            "variant_level_ready": bool(variants) and all(v["scope"] == VARIANT for v in variants)}


def measured_trial(trial: dict[str, Any], booking_rows: Iterable[Row], sales_rows: Iterable[Row], *, zone: ZoneInfo) -> dict[str, Any]:
    """The trial with numbers counted from our own facts; a hand-entered trial is returned unchanged."""
    campaigns = {str(a["promotion_campaign_id"]) for a in trial.get("arms") or () if a.get("promotion_campaign_id")}
    if not campaigns:
        return trial
    start, until = event_window(str(trial["date_from"]), str(trial["date_to"]), zone=zone)
    found = outcomes(trial, attribute(booking_rows, sales_rows, campaign_ids=campaigns, start=start, until=until))
    return {**trial, "arms": [dict(v) for v in found["variants"]], "shared_campaigns": found["shared_campaigns"]}


__all__ = ["CANON_PROMOTION_ATTRIBUTION", "PromotionAttribution", "attribute", "event_window", "measured_trial", "outcomes"]
