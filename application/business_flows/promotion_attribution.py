"""Scoped promotion evidence. CRM won is not a payment or verified conversion."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows.customer_timeline_sources import parse_timestamp
from contracts.product_contract import CommercialScope

CANON_PROMOTION_ATTRIBUTION = True
Row = tuple[int | str, dict[str, Any]]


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
    return (datetime.combine(start_d, time.min, tzinfo=zone).astimezone(UTC),
            datetime.combine(end_d + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC))


def scoped_rows(rows, *, business_id=None, tenant_id=None):
    """Tenant is authenticated by event owner; explicit conflicting payload scopes never pass."""
    return [(at, p) for at, p in rows if str(p.get("business_id") or "") == (business_id or "")
            and (not p.get("tenant_id") or p["tenant_id"] == tenant_id)]


def _ms(raw):
    return raw if type(raw) is int else int(parse_timestamp(raw, field="occurred_at").timestamp() * 1000)


def _bind(items, key, value):
    if key:
        items[key] = value if key not in items else items[key] if items[key] == value else None


def touches(rows, *, business_id=None, tenant_id=None):
    slots, campaigns, candidates = {}, {}, []
    for raw, p in scoped_rows(rows, business_id=business_id, tenant_id=tenant_id):
        step, cid, sid, at = p.get("step"), p.get("promotion_id"), p.get("slot_id"), _ms(raw)
        if step == "slot_opened" and p.get("offering_id"):
            _bind(slots, sid, (p["offering_id"], p.get("direction_id")))
        elif step == "promotion_saved":
            known = slots.get(sid) or (None, None)
            off, direction = p.get("offering_id") or known[0], p.get("direction_id") or known[1]
            if known[0] and off != known[0] or known[1] and direction != known[1]:
                off, direction = None, None
            selection = None
            if "commercial_scope" in p:
                try:
                    selection = CommercialScope.from_mapping(p["commercial_scope"])
                    if (selection.tenant_id, selection.business_id) != (tenant_id, business_id) or selection.scope_type != p.get("scope_type"):
                        raise ValueError("scope mismatch")
                    if selection.scope_type == "OFFERING" and (off, direction) != (selection.offering_id, selection.direction_id):
                        raise ValueError("slot scope mismatch")
                except (TypeError, ValueError):
                    _bind(campaigns, cid, None)
                    continue
            _bind(campaigns, cid, (sid, p.get("channel"), p.get("source_token"), off, direction, p.get("scope_type"), selection))
        elif cid in campaigns and step in ("promotion_opened", "booked") and p.get("customer_id"):
            candidates.append((at, p))
    token_counts = Counter(binding[2] for binding in campaigns.values() if binding)
    out = []
    for at, p in candidates:
        cid = p["promotion_id"]
        binding = campaigns.get(cid)
        if not binding:
            continue
        sid, channel, token, off, direction, scope, selection = binding
        if not sid or sid != p.get("slot_id") or (sid in slots and slots[sid] is None) or not token or token_counts[token] != 1 or p.get("source_token", token) != token:
            continue
        if selection:
            try:
                if p.get("source_token") != token or ("commercial_scope" in p and CommercialScope.from_mapping(p["commercial_scope"]) != selection):
                    continue
            except (TypeError, ValueError):
                continue
        if p.get("offering_id") and p["offering_id"] != off or p.get("direction_id") and p["direction_id"] != direction:
            continue
        out.append(dict(customer_id=str(p["customer_id"]), campaign_id=cid, channel=channel, slot_id=sid,
                        kind="booked" if p["step"] == "booked" else "opened", at_ms=at, source_token=token,
                        offering_id=off, direction_id=direction, scope_type=scope, business_id=business_id,
                        commercial_scope=asdict(selection) if selection else None))
    return out


def matching_product(touch, outcome):
    if not touch.get("business_id"):
        return False
    selection = touch.get("commercial_scope")
    if selection:
        selection = CommercialScope.from_mapping(selection)
        off, direction = outcome.get("offering_id"), outcome.get("direction_id")
        if selection.scope_type == "BUSINESS":
            return True
        if selection.scope_type == "DIRECTION":
            return bool(off) and direction == selection.direction_id
        if selection.scope_type == "OFFERING_GROUP":
            return off in selection.offering_ids and (not selection.direction_id or direction == selection.direction_id)
        return off == selection.offering_id and direction == selection.direction_id
    if touch.get("scope_type") == "BUSINESS" and not touch.get("offering_id") and not touch.get("direction_id"):
        return True
    return (bool(touch.get("offering_id")) and touch["offering_id"] == outcome.get("offering_id")
            and touch.get("direction_id") == outcome.get("direction_id"))


def attribute(booking_rows: Iterable[Row], sales_rows: Iterable[Row], *, campaign_ids: set[str],
              start: datetime, until: datetime, business_id=None, tenant_id=None) -> PromotionAttribution:
    lo, hi = int(start.timestamp() * 1000), int(until.timestamp() * 1000)
    ts = [t for t in touches(booking_rows, business_id=business_id, tenant_id=tenant_id) if lo <= t["at_ms"] < hi]
    leads, wins = {}, {}
    for at, p in scoped_rows(sales_rows, business_id=business_id, tenant_id=tenant_id):
        if p.get("step") == "lead_inbound":
            _bind(leads, p.get("lead_id"), {k: p.get(k) for k in ("customer_id", "offering_id", "direction_id", "promotion_id")})
        elif p.get("step") == "lead_event" and p.get("stage") == "won":
            lid, ms = p.get("lead_id"), _ms(at)
            wins[lid] = min(wins.get(lid, ms), ms)
    sets = {k: defaultdict(set) for k in ("l", "b", "w", "sl", "sb", "sw")}
    for t in ts:
        if t["campaign_id"] not in campaign_ids:
            continue
        for kind in ("l", "b") if t["kind"] == "booked" else ("l",):
            sets[kind][t["campaign_id"]].add(t["customer_id"])
            sets["s" + kind][t["source_token"]].add(t["customer_id"])
    for lid, at in wins.items():
        lead = leads.get(lid)
        matches = [t for t in ts if lead and t["kind"] == "booked" and t["at_ms"] <= at < hi
                   and t["customer_id"] == lead["customer_id"] and matching_product(t, lead)
                   and (not lead["promotion_id"] or lead["promotion_id"] == t["campaign_id"])]
        if len({t["campaign_id"] for t in matches}) == 1 and matches[0]["campaign_id"] in campaign_ids:
            t = matches[0]
            sets["w"][t["campaign_id"]].add(t["customer_id"])
            sets["sw"][t["source_token"]].add(t["customer_id"])
    return PromotionAttribution(*({k: frozenset(v) for k, v in d.items()} for d in sets.values()))
