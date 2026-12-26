"""Shared read side for business flows: ordered payloads of one event type."""

from __future__ import annotations

import hashlib
from typing import Any

from core.events.read_model_support import best_effort_iter_events

CANON_BUSINESS_FLOW_PROJECTION = True


LEGACY_ATTRIBUTED = "legacy_leads_attributed"


def legacy_quarantine_enabled() -> bool:
    from config.env_flags import env_bool

    return env_bool("BAI_SALES_LEGACY_QUARANTINE_ENABLED", False)


def legacy_attribution(payloads: list[dict[str, Any]]) -> dict[str, str]:
    """Migration evidence from the existing signed sales_pipeline event owner only.

    A conflicting business claim is never interpreted as a successful transfer.
    """
    result: dict[str, str] = {}
    conflicting: set[str] = set()
    for fact in payloads:
        if fact.get("step") != LEGACY_ATTRIBUTED:
            continue
        lead, business = str(fact.get("lead_id") or "").strip(), str(fact.get("business_id") or "").strip()
        if not lead or not business:
            continue
        if lead in result and result[lead] != business:
            conflicting.add(lead)
        else:
            result[lead] = business
    return {lead: business for lead, business in result.items() if lead not in conflicting}


def legacy_quarantine(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Owner audit shows only opaque IDs/counts; no pre-D2 customer PII."""
    attributed = legacy_attribution(payloads)
    unscoped: dict[str, int] = {}
    for fact in payloads:
        if fact.get("step") == LEGACY_ATTRIBUTED or fact.get("business_id"):
            continue
        lead = str(fact.get("lead_id") or "").strip()
        if lead and lead not in attributed:
            unscoped[lead] = unscoped.get(lead, 0) + 1
    return [{"lead_id": lead, "facts": count} for lead, count in sorted(unscoped.items())]




def flow_rows(
    event_store: Any,
    *,
    tenant_id: str,
    event_type: str,
    user_id: str | None = None,
    business_id: str | None = None,
    strict: bool = False,
) -> list[tuple[int, dict[str, Any]]]:
    """Tracked flow payloads oldest-first with their recorded ``timestamp_ms``."""
    from contracts.event_store import iter_events_strict

    # Revisioned event changes must follow durable append order, not wall-clock
    # timestamps (PostgreSQL may assign another random ID in the same millisecond).
    use_append_order = (event_type in {"event_series@v1","bookings@v1"} or strict and event_type in {"sales_pipeline@v1", "business_admin@v1"}) and callable(getattr(event_store, "iter_events", None))
    if use_append_order:
        events = list(event_store.iter_events(tenant_id=tenant_id, event_type=event_type, start_ms=0, user_id=user_id, after_append_seq=0))
    else:
        events = list(iter_events_strict(event_store, tenant_id=tenant_id, event_type=event_type, start_ms=0, user_id=user_id)) if strict else best_effort_iter_events(
            event_store=event_store,
            where=f"business_flows.{event_type}",
            tenant_id=str(tenant_id),
            event_types=(str(event_type),),
            start_ms=0,
            end_ms=None,
            user_id=user_id,
        )
    is_sales_migration = event_type == "sales_pipeline@v1" and legacy_quarantine_enabled()
    migration = legacy_attribution([dict(ev["payload"]) for ev in events
                                    if isinstance(ev.get("payload"), dict)]) if is_sales_migration else {}
    wanted = str(business_id or "").strip()
    def visible(event: dict[str, Any]) -> bool:
        if str(event.get("event_type") or event.get("type")) != event_type:
            return False
        if business_id is None:
            return True
        fact = event.get("payload")
        if not wanted or not isinstance(fact, dict):
            return False
        owning = str(fact.get("business_id") or "").strip()
        if owning:
            return owning == wanted
        return bool(is_sales_migration and migration.get(str(fact.get("lead_id") or "")) == wanted)

    rows = [ev for ev in events if visible(ev)]
    if not use_append_order:
        rows.sort(key=lambda ev: int(ev.get("timestamp_ms") or 0))
    return [(int(ev.get("timestamp_ms") or 0), dict(ev["payload"])) for ev in rows if isinstance(ev.get("payload"), dict)]



def bookings_business_scope_required() -> bool:
    from config.env_flags import env_bool
    return env_bool("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", False)  # P5-7, default OFF: pre-P5 tenant-wide bookings


def scoped_flow_events() -> tuple[str, ...]:
    """Tag new sales and booking facts with a selected business; read gating remains independently controlled."""
    return ("sales_pipeline@v1", "bookings@v1", "partners@v1", "offer_ladder@v1")


def bookings_facts(payloads: list[dict[str, Any]], *, business_id: str, strict_scope: bool = False) -> list[dict[str, Any]]:
    """P5-7: bookings@v1 facts of ONE business (same strict rule as flow_payloads(business_id=...): unscoped
    legacy facts are never shown to a business). Flag off -> unchanged tenant-wide list."""
    if not strict_scope and not bookings_business_scope_required():
        return payloads
    wanted = str(business_id or "").strip()
    return [p for p in payloads if wanted and isinstance(p, dict) and str(p.get("business_id") or "").strip() == wanted]


def bookings_quarantine(payloads: list[dict[str, Any]]) -> list[str]:
    """Slot ids whose bookings facts carry no business (pre-P5 legacy) — tenant-owner count only."""
    return sorted({str(p.get("slot_id") or "") for p in payloads
                   if isinstance(p, dict) and not str(p.get("business_id") or "").strip()} - {""})


def flow_payloads(
    event_store: Any,
    *,
    tenant_id: str,
    event_type: str,
    user_id: str | None = None,
    business_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return tracked flow payloads oldest-first (tenant-wide when user_id is None)."""
    return [p for _, p in flow_rows(event_store, tenant_id=tenant_id, event_type=event_type, user_id=user_id, business_id=business_id)]


def stable_id(prefix: str, *parts: object) -> str:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]
    return f"{prefix}_{digest}"


__all__ = ["CANON_BUSINESS_FLOW_PROJECTION", "flow_payloads", "stable_id"]


def exact_owner_transition(store,tenant,business,actor,request,decision,correlation,*,event_type,source,key,replay):
    """Existing scoped append-order reducer proves an effective and still-current local owner transition."""
    rows=[e for e in store.iter_events(tenant_id=tenant,event_type=event_type,start_ms=0,after_append_seq=0) if e.get("payload",{}).get("business_id")==business]
    hits=[(i,e) for i,e in enumerate(rows) if e.get("decision_id")==decision and e.get("correlation_id")==correlation and e.get("user_id")==actor and e.get("source")==source]
    if request is None or len(hits)!=1 or hits[0][1]["payload"].get("owner_request")!=request: raise ValueError("owner_receipt_missing")
    index,event=hits[0];facts=[e["payload"] for e in rows];identifier=event["payload"][key]
    before,after,current=(replay(facts[:end]).get(identifier) for end in (index,index+1,len(facts)))
    if after is None or after==before or current!=after: raise ValueError("owner_readback_changed")
    return current,facts,event["event_id"]


def current_owner_transition_receipt(store,tenant,business,actor,body,details,*,event_type,result_key,read_receipt,decision=None,correlation=None):
    from application.decisioning.authenticated_command import durable_experiment_owner
    from core.events.log import EventLog
    try:
        if decision is None and not any(e.get("user_id")==actor and e.get("source")=="runtime_executor" and e.get("correlation_id")==details["correlation_id"] and e.get("payload",{}).get("action")==event_type for e in EventLog(store,tenant=tenant).get_events(details["decision_id"],"decision_executed")): return False
        return (durable_experiment_owner(store,tenant,business,actor) and details.get(result_key)==read_receipt(store,tenant,business,actor,body,decision or details["decision_id"],correlation or details["correlation_id"]) and durable_experiment_owner(store,tenant,business,actor))
    except (AttributeError,KeyError,ValueError,TypeError,RuntimeError,OSError): return False
