"""Import a ClientPlatform SQLite database into BusinessAIOS flow facts.

    python -m scripts.migration.donor_import --donor clientplatform.db --business-id B --target-business-id TARGET --tenant T --owner-user-id U
        (dry-run: prints what would be imported, writes nothing)
    ... --apply --events-db runtime/data/<tenant>/events.db
        (appends missing facts; identical re-run is a no-op, conflicting imports fail)

For existing businesses, use the explicit target and enabled business isolation.
Unverified tenant-wide financial, partner and employee data is excluded and reported.

The donor database is opened read-only (``mode=ro``). Apply uses one SQLite
writer transaction from target authorization and planning through durable append.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from typing import Any

from application.business_autonomy.support_case_registry import SupportCaseRegistry
from application.business_flows import donor_import as ci
from application.business_flows.projection import bookings_business_scope_required
from application.organization.projector import active_businesses
from config.env_flags import env_bool
from contracts.event_store import append_event_strict
from core.admin import roles_read_model as rr
from runtime.platform.donor_db_reader import read_donor


def run(args: argparse.Namespace, *, store: Any = None) -> dict[str, Any]:
    if not args.apply:
        return _run(args, store=store)
    if store is None:
        raise SystemExit("--apply requires --events-db")
    atomic_write = getattr(store, "atomic_write", None)
    if not callable(atomic_write):
        raise ValueError("donor apply requires an atomic target event store")
    with atomic_write():
        return _run(args, store=store)


def _run(args: argparse.Namespace, *, store: Any) -> dict[str, Any]:
    target = str(getattr(args, "target_business_id", "") or "").strip()
    active = active_businesses(store, tenant_id=args.tenant) if store is not None else {}
    if active and not target:
        raise ValueError("--target-business-id is required for an existing business; no implicit attribution")
    if target and store is not None:
        if not (rr.business_role_bindings_enabled() and bookings_business_scope_required() and env_bool("BAI_SALES_BUSINESS_SCOPE_REQUIRED", False)):
            raise ValueError("target business isolation must be enabled before import")
        bindings = rr.role_bindings(store, tenant_id=args.tenant, user_id=args.owner_user_id)
        if target not in active or not (rr.platform_admin(args.owner_user_id) or bindings.get("", set()) & rr.TENANT_OWNER_ROLES):
            raise ValueError("target business or tenant owner is not verified")
    rows = read_donor(args.donor, args.business_id)
    links = ci.verified_customer_links(rows, store=store, tenant_id=args.tenant, business_id=target) if target and store is not None else {}
    lead_links, deferred_leads = ci.verified_native_lead_links(rows, store=store, tenant_id=args.tenant, business_id=target) if target else ({}, {})
    facts, skipped = ci.build_facts(rows, owner_user_id=args.owner_user_id, target_business_id=target, source_business_id=args.business_id, customer_links=links, lead_links=lead_links, deferred_leads=deferred_leads)
    todo = ci.plan(facts, iter_events=store.iter_events if store is not None else None, tenant_id=args.tenant, payment_rows=rows.get("business_payments", ()), deferred_leads=deferred_leads)
    support, support_pending, support_skipped = SupportCaseRegistry.plan_clientplatform_import(
        rows=rows, tenant_id=args.tenant, business_id=target if store is not None else "",
        source_business_id=args.business_id, event_store=store,
    )
    report = {
        "mode": "apply" if args.apply else "dry-run", "target_business_id": target or None,
        "target_verified": bool(target and store is not None), "verified_customer_links": len(links),
        "verified_native_lead_links": len(lead_links),
        "deferred_native_leads": len(deferred_leads),
        "payment_evidence_mode": "canonical_outcome" if {"business_payment_outcome_evidence", "business_outcome_events"} & rows.keys() else "legacy_owner_record",
        "donor_rows": {t: len(v) for t, v in rows.items()},
        "facts_total": len(facts) + len(support),
        "already_imported": len(facts) - len(todo) + len(support) - len(support_pending),
        "to_import": dict(Counter([f"{f.event_type}:{f.payload.get('step', 'role')}" for f in todo] +
                                  [e["payload"]["fact_type"] for e in support_pending])),
        "skipped": {**skipped, **support_skipped},
    }
    if args.apply:
        if store is None:
            raise SystemExit("--apply requires --events-db")
        for f in todo:
            append_event_strict(store, tenant_id=args.tenant, event=ci.to_event(f, tenant_id=args.tenant))
        for event in support_pending:
            append_event_strict(store, tenant_id=args.tenant, event=event)
        report["written"] = len(todo) + len(support_pending)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--donor", required=True)
    ap.add_argument("--business-id", required=True)
    ap.add_argument("--target-business-id", default="", help="Explicit active BusinessAIOS business; scoped import only")
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--owner-user-id", required=True)
    ap.add_argument("--events-db", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    if args.events_db:
        from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

        with SqliteEventStore(args.events_db) as store:
            report = run(args, store=store)
    else:
        report = run(args)
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
