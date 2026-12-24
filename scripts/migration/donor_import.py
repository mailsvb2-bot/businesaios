"""Import a ClientPlatform database (SQLite file or PostgreSQL) into BusinessAIOS.

    python -m scripts.migration.donor_import --donor clientplatform.db --business-id B --target-business-id TARGET --tenant T --owner-user-id U
        (dry-run: prints what would be imported, writes nothing)
    ... --apply --events-db runtime/data/<tenant>/events.db
        (appends missing facts; identical re-run is a no-op, conflicting imports fail)

For existing businesses, use the explicit target and enabled business isolation.
Unverified tenant-wide financial, partner and employee data is excluded and reported.

PostgreSQL: ``--donor env:NAME``, where NAME is an environment variable with the
address. ``--with-customers`` (needs a target business) also creates customer cards
in the encrypted CRM, event pages, programs and enrollments through their owners;
provider tokens and passwords are never read and are entered again by the owner.

The donor database is opened read-only, in one snapshot. Apply uses one SQLite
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
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.organization.registry import active_businesses
from application.public_site.event_landing_registry import EventLandingRegistry
from bootstrap.bootstrap_config_surface import build_bootstrap_config_surface
from config.env_flags import env_bool
from contracts.customer import CustomerIdentityConflict
from contracts.event_store import append_event_strict
from contracts.landing_page import EventLandingContent
from core.admin import roles_read_model as rr
from crm.customer_registry import CustomerRegistry
from reliability.idempotency_sqlite_backend import SQLiteIdempotencyStore
from runtime.platform.donor_db_reader import read_donor
from security.secret_vault import build_default_secret_vault


def run(args: argparse.Namespace, *, store: Any = None) -> dict[str, Any]:
    rows = read_donor(args.donor, args.business_id)
    if not args.apply:
        return _run(args, store=store, rows=rows)
    if store is None:
        raise SystemExit("--apply requires --events-db")
    atomic_write = getattr(store, "atomic_write", None)
    if not callable(atomic_write):
        raise ValueError("donor apply requires an atomic target event store")
    owned = None
    if getattr(args, "with_customers", False):
        _run(argparse.Namespace(**{**vars(args), "apply": False}), store=store, rows=rows)  # target, rights and conflicts first
        owned = OwnedRecords(args, rows, store)
        owned.customers()
    with atomic_write():  # refusals and permissions commit together with the people and events they protect
        report = _run(args, store=store, rows=rows)
    if owned:
        owned.pages()
        owned.programs()
        report["owned_records"] = dict(owned.done)
    return report


class OwnedRecords:
    """Records whose canonical owners encrypt or validate them; every write is idempotent, so a stopped run is repeated."""

    def __init__(self, args: argparse.Namespace, rows: Any, store: Any) -> None:
        if not args.target_business_id:
            raise ValueError("--with-customers requires --target-business-id")
        self.rows, self.done = rows, Counter()
        self.scope = {"tenant_id": args.tenant, "business_id": args.target_business_id}
        self.actor, self.people = str(args.owner_user_id), {}
        path = build_bootstrap_config_surface().api_idempotency_path
        path.parent.mkdir(parents=True, exist_ok=True)
        claims, vault = SQLiteIdempotencyStore(path), build_default_secret_vault()
        self.crm = CustomerRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        self.landings = EventLandingRegistry(event_store=store, idempotency_store=claims, pii_vault=vault)
        self.courses = ProgramPublicationRegistry(event_store=store, idempotency_store=claims, customer_registry=self.crm)

    def _attach(self, donor_id: str, channel: str, subject: object, name: object) -> None:
        if not str(subject or "").strip():
            return
        known = self.people.get(donor_id)
        common = {**self.scope, "channel": channel, "external_subject": str(subject), "display_name": str(name or "").strip()[:200] or None}
        try:
            if known:
                self.crm.attach_identity(customer_id=known, **common)
            else:
                self.people[donor_id] = self.crm.ensure_customer_identity(**common).customer.customer_id
            self.done["customer_identities"] += 1
        except (CustomerIdentityConflict, ValueError):  # another person already owns it, or it is not a valid address
            self.done["customer_identities:needs_owner_review"] += 1

    def customers(self) -> None:
        names = {r["id"]: r.get("display_name") for r in self.rows.get("customers", []) if r.get("status", "active") == "active"}
        for i in sorted(self.rows.get("customer_identities", []), key=lambda r: (str(r["customer_id"]), str(r["platform"]), str(r["id"]))):
            if i["customer_id"] in names and i.get("status") == "active":
                self._attach(i["customer_id"], str(i["platform"]), i["external_subject"], i.get("display_name") or names[i["customer_id"]])
        for r in self.rows.get("clientplatform_event_registrations", []):
            person = r["customer_id"] if r.get("customer_id") in names else f"registration:{r['identity_hash']}"
            self._attach(person, "email", r["email"], r["name"])
            if person in self.people:
                self._attach(person, "phone", r.get("phone"), r["name"])

    def pages(self) -> None:
        for r in self.rows.get("clientplatform_event_landing_profiles", []):
            scope = {**self.scope, "event_id": ci.event_id(r["event_id"])}
            write = {**scope, "actor_id": self.actor, "idempotency_key": f"cp-landing:{r['event_id']}"}
            draft, live = (EventLandingContent.from_payload(json.loads(r[k])) if r.get(k) else None for k in ("draft_json", "published_json"))
            try:
                self.landings.create(**write, content=live or draft, source="manual", webinar=True)
                if live:
                    self.landings.transition(**{**write, "idempotency_key": write["idempotency_key"] + ":publish"}, action="publish", expected_revision=1)
                    if draft != live:
                        self.landings.transition(**{**write, "idempotency_key": write["idempotency_key"] + ":draft"}, action="save", expected_revision=1, content=draft)
                self.done["event_pages"] += 1
            except (RuntimeError, ValueError) as exc:  # a draft event has no public page; an edited page is never overwritten
                self.done[f"event_pages:{exc}"] += 1

    def programs(self) -> None:
        lessons: dict[str, list[dict[str, Any]]] = {}
        for r in sorted(self.rows.get("lessons", []), key=lambda x: int(x["position"])):
            if r["status"] == "active":
                lessons.setdefault(r["program_id"], []).append({"title": r["title"], "content_kind": r["content_kind"], "content_ref": r["content_ref"]})
        courses = {}
        for r in self.rows.get("programs", []):
            write = {**self.scope, "actor_id": self.actor, "title": r["title"], "lessons": lessons.get(r["id"], []), "idempotency_key": f"cp-program:{r['id']}"}
            try:
                if r["status"] == "active":
                    courses[r["id"]] = self.courses.publish(**write)["id"]
                elif r["status"] == "draft":
                    self.courses.create_draft(**write)
                self.done[f"programs:{r['status']}"] += 1
            except (RuntimeError, ValueError) as exc:
                self.done[f"programs:{exc}"] += 1
        for r in self.rows.get("enrollments", []):
            course, person = courses.get(r["program_id"]), self.people.get(r["customer_id"])
            if r["status"] != "active" or not course or not person:
                self.done["enrollments:not_active_or_unmatched"] += 1
                continue
            self.courses.enroll_customer(**self.scope, actor_id=self.actor, program_id=course, customer_id=person)
            self.done["enrollments"] += 1
        # Delivery receipts of another system are not evidence for this one: lesson progress is reported, not forged.
        self.done["lesson_progress:kept_in_clientplatform_only"] += len(self.rows.get("lesson_progress", []))


def _registration_owners(rows: Any, store: Any, scope: dict[str, str]) -> dict[str, str]:
    found = {str(r["id"]): CustomerRegistry.active_identity_owner(store, **scope, channel="email", external_subject=str(r["email"]))
             for r in rows.get("clientplatform_event_registrations", [])}
    return {rid: owner for rid, owner in found.items() if owner}


def _run(args: argparse.Namespace, *, store: Any, rows: Any) -> dict[str, Any]:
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
    owners = _registration_owners(rows, store, {"tenant_id": args.tenant, "business_id": target}) if target and store is not None else {}
    links = ci.verified_customer_links(rows, store=store, tenant_id=args.tenant, business_id=target) if target and store is not None else {}
    lead_links, deferred_leads = ci.verified_native_lead_links(rows, store=store, tenant_id=args.tenant, business_id=target) if target else ({}, {})
    facts, skipped = ci.build_facts(rows, owner_user_id=args.owner_user_id, target_business_id=target, source_business_id=args.business_id, customer_links=links, lead_links=lead_links, deferred_leads=deferred_leads, registration_owners=owners)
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
    ap.add_argument("--donor", required=True, help="SQLite path or env:NAME with a PostgreSQL address")
    ap.add_argument("--business-id", required=True)
    ap.add_argument("--target-business-id", default="", help="Explicit active BusinessAIOS business; scoped import only")
    ap.add_argument("--with-customers", action="store_true", help="Also import customer cards, event pages, programs and enrollments")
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
