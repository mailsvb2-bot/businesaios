"""Read-only creative trial observations from the canonical publication and promotion owners.

A route verified by the cabinet is not proof of an impression or paid conversion.
The public acquisition URL may also be used organically; never feed these counts
into the owner-entered winner/apply path, provider budgets or conversion uploads.
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict
from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from application.business_flows import promotion_attribution as pa


def analytics_zone(env=None):
    e = os.environ if env is None else env
    name = (e.get("BAI_ANALYTICS_TIMEZONE") or e.get("BAI_YANDEX_DIRECT_REPORT_TIMEZONE") or "Europe/Moscow").strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError("analytics timezone is invalid") from exc


def publication_observations(admin_rows, booking_rows, *, scope, base_url, now_ms):
    """Reuse exact scoped publication lifecycle and immutable promotion bindings."""
    contacts = [t for t in pa.touches(booking_rows, include_source_time=True, **scope)
                if t["commercial_scope"] and 0 < (t["source_saved_at_ms"] or 0) < t["at_ms"] <= now_ms]
    jobs = {}
    pa._publication_candidates(admin_rows, booking_rows, scope, base_url, jobs=jobs, observed_touches=contacts)
    urls = Counter(url for url, _, _, _ in jobs.values())
    objects = Counter(identity for _, identities, _, _ in jobs.values() for identity in identities)
    saved = {t["campaign_id"]: t["source_saved_at_ms"] for t in contacts}
    return contacts, {
        job: ("ambiguous_publication", None) if urls[url] != 1 or any(objects[i] != 1 for i in identities)
        else ("unavailable", None) if not publication[0] or not publication[1] or latest > now_ms or saved.get(publication[1][0], now_ms) >= publication[0]
        else ("observed", publication) for job, (url, identities, publication, latest) in jobs.items()
    }


def outcomes(trial, observed, *, zone, now_ms):
    """Only nonambiguous, in-window, post-publication contacts; no customer IDs leave."""
    result = {"basis": "scoped_post_publication_promotion_contacts", "causality_proven": False,
              "paid_conversions_verified": False, "recommendation_authorized": False,
              "ambiguous_contacts": None, "variants": []}
    try:
        start, end = pa.event_window(trial["date_from"], trial["date_to"], zone=zone)
        if (date.fromisoformat(trial["date_to"]) - date.fromisoformat(trial["date_from"])).days >= 90:
            raise ValueError("trial_window_too_large")
        lo, hi = int(start.timestamp()*1000), min(int(end.timestamp()*1000), now_ms+1)
        arms = trial["arms"]
        if not isinstance(arms, list) or not 2 <= len(arms) <= 10 or any(
            not isinstance(a.get(k), str) or not a[k] for a in arms for k in ("variant_id", "publication_job_id")
        ):
            raise ValueError("trial_arms_invalid")
    except (KeyError, TypeError, ValueError, AttributeError):
        return {**result, "status": "unavailable"}
    if observed is None or hi <= lo:
        return {**result, "status": "unavailable"}
    contacts, jobs = observed
    window = [t for t in contacts if lo <= t["at_ms"] < hi]
    sources = defaultdict(set)
    for touch in window:
        sources[touch["customer_id"]].add(touch["campaign_id"])
    frequencies = Counter(a["publication_job_id"] for a in arms)
    variants, identities, mapped = [], Counter(a["variant_id"] for a in arms), set()
    for arm in arms:
        ident, job = arm["variant_id"], arm["publication_job_id"]
        status, publication = jobs.get(job, ("unavailable", None))
        if frequencies[job] != 1 or identities[ident] != 1:
            status = "ambiguous_publication"
        leads = bookings = None
        if status == "observed":
            verified_at, (campaign, selection), _ = publication
            mapped.add(campaign)
            # Source identity is also checked within the canonical touch owner.
            rows = [t for t in window if t["campaign_id"] == campaign and t["commercial_scope"] == selection
                    and verified_at < t["at_ms"] and len(sources[t["customer_id"]]) == 1]
            leads = len({t["customer_id"] for t in rows})
            bookings = len({t["customer_id"] for t in rows if t["kind"] == "booked"})
        variants.append({"variant_id": ident, "status": status, "contacts": leads, "bookings": bookings})
    return {**result, "status": "observed" if any(v["status"] == "observed" for v in variants) else "unavailable",
            "ambiguous_contacts": sum(len(ids) > 1 and bool(ids & mapped) for ids in sources.values()), "variants": variants}


def read_library_observations(trials, event_store, *, scope, base_url, now_ms):
    from application.business_flows.projection import flow_rows

    try:
        zone = analytics_zone()
        admin, booking = (flow_rows(event_store, event_type=kind, strict=True, **scope)
                          for kind in ("business_admin@v1", "bookings@v1"))
        observed = publication_observations(admin, booking, scope=scope, base_url=base_url, now_ms=now_ms)
    except (TypeError, ValueError, KeyError, RuntimeError, LookupError):
        zone, observed = ZoneInfo("UTC"), None
    return {key: outcomes(trial, observed, zone=zone, now_ms=now_ms) for key, trial in trials.items()}
