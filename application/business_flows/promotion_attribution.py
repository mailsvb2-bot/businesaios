"""Scoped promotion evidence. CRM won is not a payment or verified conversion."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from application.business_flows.customer_timeline_sources import parse_timestamp
from contracts import ad_signal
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



def _publication_candidates(admin_rows, booking_rows, scope, base_url):
    from application.business_flows import ad_proposals, promotions

    admin = scoped_rows(admin_rows, **scope)
    drafts = ad_proposals.replay([p for _, p in admin], business_id=scope["business_id"])
    destinations, seen, publications = {}, defaultdict(list), defaultdict(list)
    if base_url:
        for touch in touches(booking_rows, **scope):
            if touch.get("commercial_scope"):
                url = promotions.public_url(base_url, touch["source_token"])
                _bind(destinations, url, (touch["campaign_id"], touch["commercial_scope"]))
                seen[url].append(touch["at_ms"])
    for draft in drafts.values():
        history = [(_ms(at), p) for at, p in admin if p.get("draft_id") == draft.draft_id]
        targets = {tuple(str(p.get(k) or "") for k in ("account_id", "campaign_id", "ad_group_id")) for _, p in history if p.get("step") == "ad_target_selected"}
        versions = {p.get("url") for _, p in history if p.get("step") == "ad_drafted"}
        facts = [(at, p, p.get("publication") or {}) for at, p in history if p.get("step") in {"ad_publish_authorized", "ad_publication_checked"}]
        ids = {str(v.get("provider_object_id") or "") for _, _, v in facts if v.get("provider_object_id")}
        verified = [at for at, _, v in facts if v.get("status") == "verified" and v.get("provider_object_id")]
        auth = [at for at, p, v in facts if p.get("step") == "ad_publish_authorized" and p.get("provider") == "yandex_direct" and p.get("gateway") == "bootstrap.ads_write_gateway.submit_reviewed_ad_publication" and v.get("provider_object_id")]
        chosen = next(iter(targets)) if len(targets) == 1 else None
        valid = chosen and all(chosen) and versions == {draft.url} and len(ids) == 1 and verified and auth and min(at for at,p in history if p.get("step") == "ad_target_selected") <= min(auth) <= min(verified) and (draft.publication or {}).get("status") == "verified"
        for target in targets:
            if valid:
                first = min(verified)
                publication = (first, destinations.get(draft.url), seen[draft.url])
            else:
                publication = (None, None, [])  # conflict affects every historical target, not just current target
            publications[target[:2]].append(publication)
    return publications


def advertising_result_reconciliation(admin_rows, booking_rows, provider_costs, *, tenant_id, business_id, base_url):
    """Observed campaign/day costs and diagnostic candidates, never a spend allocation or conversion proof."""
    from application.business_flows.automation_policy import _sha
    from core.finance.money import minor_unit_exponent

    scope = {"tenant_id": tenant_id, "business_id": business_id}
    zone = ZoneInfo(ad_signal.DIRECT_REPORT_TIMEZONE)
    try:
        publications = _publication_candidates(admin_rows, booking_rows, scope, base_url)
        mapping_available = True
    except (TypeError, ValueError, KeyError, RuntimeError):
        publications, mapping_available = {}, False
    totals, legacy, out = defaultdict(int), defaultdict(int), []
    for receipt_id, r in provider_costs.items():
        fields = ("provider", "client_id", "campaign_id", "report_date", "account_id", ad_signal.DIRECT_REPORT_TIMEZONE_FIELD, "currency", "cost_micros", "observed_at")
        if set(r) - {"verification_contract"} != set(fields) or r.get("verification_contract") not in (None, ad_signal.DIRECT_COST_VERIFICATION_CONTRACT) or any(type(r[k]) is not str for k in fields) or any(not r[k].isascii() or not r[k].isdecimal() or len(r[k]) > (18 if k == "cost_micros" else 19) or r[k] != str(int(r[k])) for k in ("client_id", "campaign_id", "cost_micros")):
            raise ValueError("provider_cost_receipt_invalid")
        day, observed = date.fromisoformat(r["report_date"]), parse_timestamp(r["observed_at"], field="observed_at")
        client, campaign, amount = (int(r[k]) for k in ("client_id", "campaign_id", "cost_micros"))
        if not (r["provider"] == "yandex_direct" and r[ad_signal.DIRECT_REPORT_TIMEZONE_FIELD] == str(zone) and 0 < client < 2**63 and 0 < campaign < 2**63 and receipt_id == _sha(["yandex_direct", client, campaign, day.isoformat()]) and day.isoformat() == r["report_date"] and day <= observed.astimezone(zone).date() and isinstance(r["account_id"], str) and r["account_id"].strip() == r["account_id"] and 0 < len(r["account_id"]) <= 180 and r["currency"] == r["currency"].upper()):
            raise ValueError("provider_cost_receipt_conflict")
        minor_unit_exponent(r["currency"])
        cutoff = min(int(observed.timestamp()*1000), int(datetime.combine(day+timedelta(days=1), time.min, tzinfo=zone).timestamp()*1000)-1)
        possible = [p for p in publications.get((r["account_id"], r["campaign_id"]), []) if p[0] is None or p[0] <= cutoff]
        candidates = {}
        mapped = []
        for first, target, times in possible:
            valid = first is not None and target is not None and any(first <= at <= cutoff for at in times)
            if valid:
                _bind(candidates, target[0], target[1])
            mapped.append(valid)
        status = ("mapping_unavailable" if not mapping_available else "unmapped" if not candidates else
                  "unique_observed_publication_candidate" if len(candidates) == 1 and all(mapped) and all(candidates.values()) else "ambiguous_or_partial")
        strict = r.get("verification_contract") == ad_signal.DIRECT_COST_VERIFICATION_CONTRACT
        if not strict:
            status, candidates = "legacy_provenance_unverified", {}
        (totals if strict else legacy)[r["currency"]] += amount
        out.append({**r, "source_provenance": "strict_transport_v1" if strict else "legacy_observation", "receipt_id": receipt_id, "binding_status": status, "promotion_candidates": [{"promotion_id": pid, "commercial_scope": selection} for pid, selection in sorted(candidates.items()) if selection]})
    out.sort(key=lambda r: (r["report_date"], r["observed_at"], r["receipt_id"]), reverse=True)
    return {**scope, "status": "observed" if out else "no_confirmed_source", "cost_coverage_complete": False,
            "observed_cost_micros_by_currency": {k: str(v) for k, v in totals.items()}, "legacy_cost_micros_by_currency": {k: str(v) for k, v in legacy.items()}, "observed_receipt_count": len(out),
            "rows": out[:50], "rows_limited": len(out)>50, "cost_allocated": False, "roas": None, "profit_minor": None,
            "external_conversion_sent": False, "blockers": ["campaign_cost_coverage_incomplete", "provider_payment_product_source_join_missing", "margin_cost_tax_fee_missing"]}
