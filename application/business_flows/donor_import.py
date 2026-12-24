"""ClientPlatform DB -> BusinessAIOS flow facts (pure mapping for the migration tool).

Each donor row becomes the same fact the live command would have recorded
(``/add_slot``, ``/price``, ``/pay``, ``/lead_add``, ``/partner_add``, ``/post_add``,
``/role_add``), tagged with ``import_ref`` so re-running the import is a no-op.
Nothing here touches a database or the network; ``scripts/migration/donor_import.py``
reads the donor SQLite read-only and appends through the Event Store.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from application.business_flows import admin, bookings, publications, sales
from application.business_flows.projection import scoped_flow_events, stable_id

SOURCE = "donor_import"
# donor business_members.role -> core.admin.roles_read_model role ("owner" is the tenant itself)
ROLE_MAP = {"administrator": "admin", "manager": "admin", "marketer": "marketing", "content_manager": "marketing"}
LEAD_STAGE = {"new": [], "contacted": ["contact"], "qualified": ["contact", "need", "qualified"]}
LEAD_STAGE["checkout"] = [*LEAD_STAGE["qualified"], "offer", "checkout"]
LEAD_STAGE["won"] = [*LEAD_STAGE["checkout"], "paid"]
LEAD_STAGE["lost"] = ["declined"]
_BASIS = {"opted_in", "existing", "public", "unknown"}


@dataclass(frozen=True)
class Fact:
    event_type: str
    user_id: str
    timestamp_ms: int
    payload: dict[str, Any]

    @property
    def import_ref(self) -> str:
        return str(self.payload["import_ref"])

    @property
    def event_id(self) -> str:
        return stable_id("cpimp", self.event_type, self.import_ref)


def iso_ms(value: object, default: int = 0) -> int:
    if not value:
        return default
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return default
    return int((dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)).timestamp() * 1000)


Rows = Mapping[str, list[Mapping[str, Any]]]


def _decimal_subject(value: str) -> bool:
    return value.isascii() and value.isdecimal() and not value.startswith("0")


def _native_account_evidence(rows: Rows) -> dict[str, str]:
    from application.business_flows.delivery_routing import CUSTOMER_CONNECTION_TYPES

    accounts: dict[str, str] = {}
    for platform in ("telegram", "vk", "max"):
        active = [r for r in rows.get("connections", []) if r.get("platform") == platform
                  and r.get("status") == "active" and r.get("connection_type") in CUSTOMER_CONNECTION_TYPES[platform]]
        # Do not silently choose another bot, even for the same provider.
        if len(active) == 1 and _decimal_subject(account := str(active[0].get("external_account_id") or "")):
            accounts[platform] = account
    return accounts


def _verified_native_inbound_routes(store: Any, *, tenant_id: str, business_id: str, accounts: Mapping[str, str]) -> dict[tuple[str, str], tuple[str, int]]:
    """Bind the existing runtime inbound opportunity to its original receipt.

    Use the earliest exact receipt for deterministic historical annotations;
    verify that the current canonical lead still belongs to the same route.
    """
    if not accounts:
        return {}
    routes: dict[tuple[str, str], tuple[str, int]] = {}
    history = []
    for ev in store.iter_events(tenant_id=tenant_id, start_ms=0, end_ms=None, event_type="sales_pipeline@v1"):
        p = ev.get("payload") or {}
        if p.get("business_id") != business_id or p.get("tenant_id") not in (None, tenant_id):
            continue
        history.append((int(ev["timestamp_ms"]), p))
        if p.get("step") != "lead_inbound" or p.get("tenant_id") != tenant_id:
            continue
        platform = str(p.get("source") or "")
        account = accounts.get(platform)
        subject = str(p.get("customer_id") or "")
        correlation = ev.get("correlation_id") or ev.get("decision_id")
        expected_source = "runtime_effects.track" if platform == "telegram" else "tracking"
        if (not account or ev.get("source") != expected_source or not ev.get("decision_id") or not correlation
                or p.get("surface") != "messenger" or str(ev.get("user_id")) != subject or str(p.get("user_id")) != subject
                or not _decimal_subject(subject) or p.get("provider_account_id") != account):
            continue
        source_ref = f"{platform}-bot:{account}"
        lid = stable_id("lead", f"channel:{platform}:{source_ref}:{subject}")
        if p.get("dedupe_key") != f"customer-message:{platform}:{source_ref}:{correlation}" or p.get("lead_id") != lid:
            continue
        if sales.native_followup_route(business_id, platform, subject, account, str(p.get("conversation_ref") or "")):
            stamp = int(ev["timestamp_ms"])
            prior = routes.get((platform, subject))
            if prior is None or stamp < prior[1]:
                routes[(platform, subject)] = (lid, stamp)
    # A historical receipt alone does not grant today's route if an
    # inconsistent target event replaced the lead or changed its owner.
    current = sales.replay([p for _, p in sorted(history, key=lambda row: row[0])]).leads
    result = {}
    for (platform, subject), (lid, stamp) in routes.items():
        lead = current.get(lid)
        if lead and (lead.source, lead.customer_id, lead.provider_account_id) == (platform, subject, accounts[platform]) and sales.native_followup_route(
            business_id, platform, subject, accounts[platform], lead.conversation_ref
        ):
            result[(platform, subject)] = (lid, stamp)
    return result


def verified_customer_links(rows: Rows, *, store: Any, tenant_id: str, business_id: str) -> dict[str, tuple[str, str]]:
    from crm.customer_registry import CustomerRegistry

    active = {str(r["id"]) for r in rows.get("customers", []) if r.get("status") == "active"}
    accounts = _native_account_evidence(rows)
    inbound = _verified_native_inbound_routes(store, tenant_id=tenant_id, business_id=business_id, accounts=accounts)
    owners, links = {}, {}
    alternatives: dict[str, set[tuple[str, str]]] = {}
    for r in rows.get("customer_identities", []):
        cid, platform, subject = str(r["customer_id"]), str(r["platform"]), str(r.get("external_subject") or "")
        if cid not in active or r.get("status") != "active" or platform not in {"telegram", "vk", "max"} or not subject:
            continue
        owner = CustomerRegistry.active_identity_owner(store, tenant_id=tenant_id, business_id=business_id, channel=platform, external_subject=subject)
        if owner and owners.setdefault(cid, owner) != owner:
            raise ValueError("donor identities resolve to different target customers")
        if not owner or not _decimal_subject(subject):
            continue
        if platform == "telegram":
            if links.setdefault(cid, (owner, subject)) != (owner, subject):
                raise ValueError("ambiguous donor Telegram booking identity")
        elif (platform, subject) in inbound:
            route = bookings.booking_customer_key(subject, platform, accounts[platform])
            alternatives.setdefault(cid, set()).add((owner, route))
    for cid, candidates in alternatives.items():
        # Preserve the already supported Telegram mapping. Without it, a
        # single proven native route may activate the appointment; multiple
        # equally valid routes require explicit owner reconciliation.
        if cid not in links and len(candidates) == 1:
            links[cid] = next(iter(candidates))
    if len({owner for owner, _ in links.values()}) != len(links):
        raise ValueError("multiple donor customers share a target booking identity")
    return links


def verified_native_lead_links(rows: Rows, *, store: Any, tenant_id: str, business_id: str) -> tuple[dict[str, tuple[str, int]], dict[str, str]]:
    """Join donor ingress route → donor account/customer → target inbound lead.

    The donor uses a UUID route key; the target uses its provider account.
    Neither display names nor identical subject numbers across platforms are
    evidence. Defer modern native rows rather than create a duplicate lead
    or grant outbound authority before a verified customer message exists.
    """
    from crm.customer_registry import CustomerRegistry

    accounts = _native_account_evidence(rows)
    inbound = _verified_native_inbound_routes(store, tenant_id=tenant_id, business_id=business_id, accounts=accounts) if store is not None else {}
    active_customers = {str(r["id"]) for r in rows.get("customers", []) if r.get("status") == "active"}
    connections = {str(r["id"]): r for r in rows.get("connections", [])}
    routes = {str(r["id"]): r for r in rows.get("messenger_ingress_routes", [])}
    managed = {str(r["id"]): r for r in rows.get("managed_bots", [])}
    linked, deferred = {}, {}
    seen_targets = {}
    for row in rows.get("clientplatform_sales_leads", []):
        platform, lid, cid = str(row.get("source_kind") or ""), str(row["id"]), str(row["customer_id"])
        opportunity = str(row.get("opportunity_key") or "")
        prefix = f"channel:{platform}:route:"
        if platform == "telegram" and opportunity.startswith("managed-bot:"):
            route_id, sep, tail = opportunity.removeprefix("managed-bot:").partition(":telegram:")
            subject = tail
            route = managed.get(route_id, {})
            route_account = route.get("external_bot_id")
            expected_source_ref = f"managed_bot:{route_id}"
        elif platform in ("vk", "max") and opportunity.startswith(prefix):
            route_id, sep, subject = opportunity[len(prefix):].partition(":")
            route = routes.get(route_id, {})
            route_account = route.get("external_route_id")
            expected_source_ref = f"{platform}:route:{route_id}"
        else:
            continue  # legacy or non-messenger rows retain the existing historical mapping
        deferred[lid] = "native_route_requires_reconciliation"
        connection = connections.get(str(route.get("connection_id") or ""), {})
        account = accounts.get(platform)
        if (not sep or not _decimal_subject(subject) or not account or cid not in active_customers
                or row.get("source_ref") != expected_source_ref
                or route.get("platform") != platform or route.get("status") != "active"
                or str(route_account or "") != account
                or connection.get("platform") != platform or connection.get("status") != "active"
                or str(connection.get("external_account_id") or "") != account):
            continue
        identities = [i for i in rows.get("customer_identities", []) if i.get("status") == "active"
                      and i.get("platform") == platform and str(i.get("external_subject")) == subject]
        if len(identities) != 1 or str(identities[0].get("customer_id")) != cid:
            continue
        owner = CustomerRegistry.active_identity_owner(store, tenant_id=tenant_id, business_id=business_id,
                                                       channel=platform, external_subject=subject) if store is not None else None
        evidence = inbound.get((platform, subject))
        if not owner or not evidence:
            deferred[lid] = "awaiting_verified_live_route"
            continue
        target_id, _ = evidence
        if target_id in seen_targets:
            raise ValueError("multiple donor sales opportunities resolve to the same target lead")
        seen_targets[target_id] = lid
        linked[lid] = evidence
        deferred.pop(lid)
    return linked, deferred


def _payment_proofs(rows: Rows) -> dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] | None:
    """Modern donor snapshots require their exact canonical outcome, not mutable status alone."""
    if not {"business_payment_outcome_evidence", "business_outcome_events"} & rows.keys():
        return None  # pre-ledger source: only historical owner-recorded money, never live provider verification
    outcomes = {r["id"]: r for r in rows.get("business_outcome_events", [])}
    by_payment: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    for proof in rows.get("business_payment_outcome_evidence", []):
        by_payment.setdefault(str(proof["payment_id"]), []).append((proof, outcomes.get(proof["outcome_event_id"], {})))
    return by_payment


def _verified_payment_offering(row: Mapping[str, Any], proofs: list[tuple[Mapping[str, Any], Mapping[str, Any]]]) -> tuple[bool, str]:
    expected = {"paid": ("order_paid", "paid_at")}
    if row["status"] == "refunded":
        expected["refund"] = ("refund_recorded", "refunded_at")
    if len(proofs) != len(expected) or {p.get("operation") for p, _ in proofs} != expected.keys():
        return False, ""
    paid = next(proof for proof, _ in proofs if proof["operation"] == "paid")
    offering = str(paid.get("offering_id") or "")
    subject = f"business_offering:{offering}" if offering else f"business_payment:{row['id']}"
    if paid.get("provider") != row.get("provider") or paid.get("external_reference") != row.get("external_reference"):
        return False, ""
    for proof, outcome in proofs:
        operation = proof["operation"]
        kind, stamp = expected[operation]
        key = str(proof.get("idempotency_key") or "")
        outcome_key = f"business-payment-{operation}:{hashlib.sha256(key.encode()).hexdigest()}"
        if (not key or str(proof.get("offering_id") or "") != offering or outcome.get("idempotency_key") != outcome_key
                or outcome.get("outcome_type") != kind or outcome.get("source_type") != "business_payment"
                or outcome.get("source_id") != row["id"] or outcome.get("subject_ref") != subject
                or outcome.get("customer_id") != row.get("customer_id") or outcome.get("amount_minor") != row["amount_minor"]
                or outcome.get("currency") != row["currency"] or iso_ms(outcome.get("occurred_at")) != iso_ms(row[stamp])):
            return False, ""
    return True, offering


def event_id(donor_id: object) -> str:
    return stable_id("pev", "clientplatform", donor_id)


def _suppressions(rows: Rows, record: Any, skipped: Counter[str]) -> None:
    """A refusal is bound to the messenger address, so it also stops a lead that appears after the import."""
    subjects: dict[tuple[str, str], set[str]] = {}
    for i in rows.get("customer_identities", []):  # revoked identities included: the person may write again
        subjects.setdefault((str(i["customer_id"]), str(i["platform"])), set()).add(str(i.get("external_subject") or ""))
    for r in rows.get("clientplatform_sales_contact_suppressions", []):
        key = (str(r["customer_id"]), str(r["platform"]))
        found = sorted(subjects.get(key, set()) - {""})
        if not found:
            skipped["clientplatform_sales_contact_suppressions:no_known_address"] += 1
        for n, subject in enumerate(found):
            record("sales_pipeline@v1", "optout", ":".join(key))(iso_ms(r.get("created_at")), "contact_suppressed", f":{n}",
                source=key[1], customer_id=subject, reason=str(r.get("reason") or "opt_out"))


def _events(rows: Rows, record: Any, skipped: Counter[str], owners: Mapping[str, str]) -> None:
    from application.business_flows import event_consent
    from application.business_flows import public_events as pe
    from application.business_flows.event_owner_flow import SessionSpec, _session, _sessions_fact

    def session(r: Mapping[str, Any]) -> dict[str, Any]:
        start, end = (datetime.fromtimestamp(ms / 1000, tz=UTC) if (ms := iso_ms(r.get(k))) else None for k in ("starts_at", "ends_at"))
        try:
            return _session(SessionSpec(start, end, r.get("join_url"), r.get("provider_key")))
        except ValueError:
            skipped["clientplatform_events:join_url_not_https"] += 1
            return _session(SessionSpec(start, end, None, "pending"))

    emits, plans = {}, {}
    for r in rows.get("clientplatform_event_sessions", []):
        plans.setdefault(r["event_id"], []).append(r)
    for r in rows.get("clientplatform_events", []):
        ts, main = iso_ms(r.get("created_at")), session(r)
        emit = emits[r["id"]] = record("event_series@v1", "event", r["id"], event_id=event_id(r["id"]))
        try:
            offer = pe.normalize_session_join_url(r.get("offer_url"))
        except ValueError:
            offer = None
            skipped["clientplatform_events:offer_url_not_https"] += 1
        emit(ts, "pub_event_created", title=str(r["title"])[:200], kind=str(r["kind"]), starts_at=main["starts_at"], timezone=str(r["timezone_name"]),
             slug=str(r["public_slug"]), join_url=main["join_url"], provider_key=main["provider_key"], offer_url=offer, consent_version=str(r["consent_version"]))
        if plan := plans.get(r["id"]):
            sessions = _sessions_fact("", [session(x) for x in plan])["sessions"]
            emit(ts + 1, "pub_event_sessions", ":sessions", sessions=sessions)
        if r["status"] != "draft":
            emit(ts + 2, "pub_event_status", ":published", status="published")
        if r["status"] == "cancelled":
            emit(max(ts + 3, iso_ms(r.get("updated_at"))), "pub_event_status", ":cancelled", status="cancelled")

    registrations = {}
    for r in rows.get("clientplatform_event_registrations", []):
        if r["event_id"] not in emits:
            raise ValueError("donor event registration has no event")
        rid = stable_id("preg", event_id(r["event_id"]), r["identity_hash"])
        ts = iso_ms(r.get("registered_at"))
        emit = record("event_series@v1", "reg", r["id"], registration_id=rid, event_id=event_id(r["event_id"]))
        registrations[r["id"]] = (emit, ts)
        emit(ts, "pub_registration", email_hash=str(r["identity_hash"]), token_hash=pe._h(str(r["token"])), name=str(r["name"])[:120],
             consent_version=str(r["consent_version"]), **{k: str(r[k])[:n] for k, n in (("source", 160), ("campaign_ref", 200)) if r.get(k)})
        if owner := owners.get(str(r["id"])):
            emit(ts + 1, "pub_registration_customer", ":customer", customer_id=owner, phone_linked=False)
        else:
            skipped["clientplatform_event_registrations:customer_card_not_imported"] += 1
    for r in rows.get("clientplatform_event_registration_channels", []):
        if not (owner := owners.get(str(r["registration_id"]))):
            skipped["clientplatform_event_registration_channels:customer_card_not_imported"] += 1
            continue
        emit, ts = registrations[r["registration_id"]]
        emit(max(ts + 2, iso_ms(r.get("verified_at"))), "channel_verified", f":channel:{r['platform']}", customer_id=owner, platform=str(r["platform"]),
             external_subject=str(r["external_subject"]), digest="", marketing_consent=False)

    granted: dict[str, set[str]] = {}
    history = sorted(rows.get("clientplatform_event_commercial_consent_events", []), key=lambda x: (iso_ms(x["occurred_at"]), x["action"] == "revoke", x["id"]))
    for r in history:  # full history: a later refusal withdraws every channel, never fewer than the donor did
        emit, ts = registrations[r["registration_id"]]
        at, channels = max(ts + 3, iso_ms(r["occurred_at"])), event_consent.normalize_channels(str(r["channels_csv"]).split(","))
        if r["action"] == "revoke":
            granted[r["registration_id"]] = set()
            emit(at + 1, "event_commercial_consent_revoked", f":consent:{r['id']}", channels=list(channels))
        else:
            granted.setdefault(r["registration_id"], set()).update(channels)
            emit(at, "event_commercial_consent_granted", f":consent:{r['id']}", channels=list(channels), advertiser_label=str(r["advertiser_label"]),
                 consent_text_version=str(r["consent_text_version"]), consent_text_sha256=str(r["consent_text_sha256"]), occurred_at=str(r["occurred_at"]))
    active = {(r["registration_id"], r["platform"]) for r in rows.get("clientplatform_event_commercial_channel_state", []) if r["status"] == "active"}
    cancelled = {r["id"] for r in rows.get("clientplatform_event_registrations", []) if r["status"] == "cancelled"}
    if any((rid, channel) not in active for rid, channels in granted.items() if rid not in cancelled for channel in channels):
        raise ValueError("donor consent history grants a channel that its current state does not allow; nothing was imported")
    for r in rows.get("clientplatform_event_registrations", []):
        if r["id"] in cancelled:  # last: a cancelled registration keeps neither messages nor permission
            emit, ts = registrations[r["id"]]
            last = max([ts + 5, *(iso_ms(x["occurred_at"]) + 5 for x in history if x["registration_id"] == r["id"])])
            emit(last, "pub_registration_cancelled", ":cancelled")
            emit(last + 1, "event_commercial_consent_revoked", ":cancelled-consent")

    for r in rows.get("clientplatform_event_content_preferences", []):
        record("event_series@v1", "mode", f"{r['event_id']}:{r['stage']}", event_id=event_id(r["event_id"]))(
            iso_ms(r.get("created_at")), "event_content_mode", stage=str(r["stage"]), mode=str(r["mode"]))
    for r in rows.get("clientplatform_event_followup_settings", []):  # only switched-off settings: an import never starts mailings
        emit, ts = record("event_series@v1", "followups", r["business_id"]), iso_ms(r.get("created_at"))
        if not r["enabled"]:
            emit(ts, "followups_toggle", ":off", on=False)
        for segment, off in (("no_show", not r["segment_no_show"]), ("attended_unpaid", not (r["segment_attended"] and r["segment_join_signal"] and r["segment_offer_clicked"]))):
            if off:
                emit(ts + 1, "followup_segment", f":{segment}", segment=segment, on=False)


def build_facts(rows: Rows, *, owner_user_id: str, target_business_id: str = "", source_business_id: str = "", customer_links: Mapping[str, tuple[str, str]] | None = None, lead_links: Mapping[str, tuple[str, int]] | None = None, deferred_leads: Mapping[str, str] | None = None, registration_owners: Mapping[str, str] | None = None) -> tuple[list[Fact], dict[str, int]]:
    """Return facts oldest-first plus a count of skipped donor rows per table (with reason keys)."""
    out: list[Fact] = []
    skipped: Counter[str] = Counter()

    def record(event_type: str, prefix: str, donor_id: object, **identity):
        def emit(ts: int, step: str | None, suffix: str = "", user: str = owner_user_id, **fields):
            payload = {**identity, **({"step": step} if step else {}), **fields, "import_ref": f"{prefix}:{donor_id}{suffix}"}
            if target_business_id:
                if event_type not in (*scoped_flow_events(), "event_series@v1") and not (event_type == "business_admin@v1" and str(step).startswith("pub_")):
                    skipped[f"{event_type}:{step or 'role'}:scoped_owner_or_identity_required"] += 1
                    return
                payload.update(business_id=target_business_id, import_source_business_id=source_business_id)
            out.append(Fact(event_type, str(user), ts, payload))
        return emit

    refused = {(str(r["customer_id"]), str(r["platform"])) for r in rows.get("clientplatform_sales_contact_suppressions", [])}
    _suppressions(rows, record, skipped)
    _events(rows, record, skipped, registration_owners or {})
    offerings = {str(r["id"]): str(r["title"])[:120] for r in rows.get("business_offerings", [])}
    customers = {str(r["id"]): str(r.get("display_name") or "") for r in rows.get("customers", [])}

    for r in rows.get("business_offering_prices", []):
        title = offerings.get(str(r["offering_id"]))
        if not title or r.get("status") != "active":
            skipped["business_offering_prices:archived_or_unknown_offering"] += 1
            continue
        record("business_admin@v1", "price", r["id"])(iso_ms(r.get("created_at")), "price_set", offering=title,
            amount_minor=int(r["amount_minor"]), currency=str(r["currency"]).upper())

    for r in rows.get("booking_slots", []):
        start = iso_ms(r.get("starts_at"))
        title = offerings.get(str(r["offering_id"]), "Встреча")
        status = str(r.get("status") or "")
        if not start or status not in {"open", "booked", "closed", "cancelled", "completed"} or status == "booked" and not r.get("booked_customer_id"):
            skipped["booking_slots:bad_start_or_state"] += 1
            continue
        sid = stable_id("slot", start, title)
        ts = iso_ms(r.get("created_at"), start)
        emit = record("bookings@v1", "slot", r["id"], slot_id=sid)
        emit(ts, "slot_opened", title=title, starts_at_ms=start, duration_min=int(r.get("duration_minutes") or 60))
        booked_at = ts
        if status in {"booked", "completed"} and r.get("booked_customer_id"):
            cust = f"cp:{r['booked_customer_id']}"
            booked_at = max(ts, iso_ms(r.get("booked_at"), ts))
            emit(booked_at, "booked", ":booked", cust, customer_id=cust)
            if target_business_id and (link := (customer_links or {}).get(str(r["booked_customer_id"]))):
                emit(booked_at + 1, "booking_customer_linked", ":identity", expected_customer_id=cust, customer_id=link[1], crm_customer_id=link[0])
        for c in rows.get("promotion_campaigns", []):  # old advertising links keep working
            if c.get("booking_slot_id") == r["id"] and c.get("status") == "active":
                channel, creative = str(c["channel"]), {k: str(c[k]) for k in ("creative_id", "headline", "primary_text", "description", "cta")}
                record("bookings@v1", "promo", c["id"], slot_id=sid)(iso_ms(c.get("created_at"), ts), "promotion_saved",
                    promotion_id="pr_" + hashlib.sha256(f"{sid}:{channel}".encode()).hexdigest()[:12], channel=channel,
                    source_token=str(c["source_token"]), creative={**creative, "style": str(c["creative_style"])})
        if status in ("closed", "cancelled", "completed"):
            closed_at = iso_ms(r.get("cancelled_at") or r.get("updated_at"), ts)
            emit(max(closed_at, booked_at + 2) if status == "completed" else closed_at, "slot_closed", ":closed")

    payment_proofs = _payment_proofs(rows)
    for r in rows.get("business_payments", []):
        offering_id = str(r.get("offering_id") or "")
        ref = str(r.get("external_reference") or r["id"]).strip()
        pid = stable_id("pay", ref.casefold())
        status, ts, refund_at = r.get("status"), iso_ms(r.get("paid_at")), iso_ms(r.get("refunded_at"))
        if status not in {"paid", "refunded"} or not ts or (status == "refunded" and (not refund_at or refund_at < ts)) or (status == "paid" and refund_at):
            skipped["business_payments:unconfirmed_or_inconsistent"] += 1
            continue
        amount, currency = int(r["amount_minor"]), str(r["currency"]).upper()
        if not 0 < amount <= admin.MAX_MINOR or currency not in admin.CURRENCIES or not 0 < len(ref) <= 120:
            skipped["business_payments:unsupported_terms"] += 1
            continue
        if payment_proofs is not None:
            verified, offering_id = _verified_payment_offering(r, payment_proofs.get(str(r["id"]), []))
            if not verified:
                skipped["business_payments:canonical_outcome_missing_or_mismatch"] += 1
                continue
        title = offerings.get(offering_id, "") or str(r.get("note") or "Оплата")[:120]
        emit = record("business_admin@v1", "pay", r["id"], payment_id=pid)
        emit(ts, "payment_recorded", offering=title, amount_minor=amount, currency=currency, reference=ref)
        if status == "refunded":
            emit(refund_at, "payment_refunded", ":refund", refund_id=stable_id("refund", r["id"]), amount_minor=amount)

    for r in rows.get("clientplatform_sales_leads", []):
        stage = str(r.get("stage") or "new")
        if stage not in LEAD_STAGE:
            skipped["clientplatform_sales_leads:unknown_stage"] += 1
            continue
        donor_id = str(r["id"])
        if reason := (deferred_leads or {}).get(donor_id):
            skipped[f"clientplatform_sales_leads:{reason}"] += 1
            continue
        if link := (lead_links or {}).get(donor_id):
            # Preserve the old owner's stage and next action as historical
            # context on the existing lead, not as a new inbound message,
            # payment, current task or permission to contact the customer.
            target_lead, receipt_at = link
            next_action = str(r.get("next_action") or "").strip()[:200]
            due_at = str(r.get("due_at") or "").strip()[:40]
            stage_label = {"new": "новый", "contacted": "контакт установлен", "qualified": "квалифицирован",
                           "checkout": "оформлял покупку", "won": "отмечен как купивший", "lost": "закрыт без покупки"}[stage]
            text = f"История ClientPlatform: этап «{stage_label}»."
            if next_action:
                text += f" Прежний следующий шаг: {next_action}"
                if due_at:
                    text += f" ({due_at})"
            record("sales_pipeline@v1", "lead", r["id"], lead_id=target_lead)(
                max(iso_ms(r.get("updated_at") or r.get("created_at")), receipt_at) + 1,
                "lead_imported_context", text=text[:300],
            )
            continue
        name = (customers.get(str(r["customer_id"])) or f"Клиент {str(r['customer_id'])[:8]}")[:80]
        source = str(r.get("source_kind") or "")[:60]
        lid = stable_id("lead", f"{name.casefold()}#{r['id']}", source.casefold())
        ts = iso_ms(r.get("created_at"))
        emit = record("sales_pipeline@v1", "lead", r["id"], lead_id=lid)
        emit(ts, "lead_added", name=name, source=source)
        if (str(r["customer_id"]), source) in refused:
            emit(ts + 60, "followup_optout", ":optout")
        cur = "discovered"
        for i, ev in enumerate(LEAD_STAGE[stage]):
            cur = sales.reduce(sales.Stage(cur), ev).value
            emit(ts + i + 1, "lead_event", f":ev{i}", event=ev, stage=cur)
        if r.get("next_action") and r.get("due_at"):
            emit(ts + 50, "lead_next", ":next", text=str(r["next_action"])[:200], due_ms=iso_ms(r["due_at"]))

    ladders = {r["id"]: i for i, r in enumerate(sorted(rows.get("commercial_ladders", []), key=lambda x: (str(x["created_at"]), x["id"]))) if r["status"] == "active"}
    for r in rows.get("commercial_ladder_steps", []):
        if r["ladder_id"] not in ladders:
            skipped["commercial_ladder_steps:archived_ladder"] += 1
            continue
        record("offer_ladder@v1", "ladder", r["id"])(iso_ms(r.get("created_at")), "ladder_step_added", step_id=stable_id("ladder", r["id"]),
            position=ladders[r["ladder_id"]] * 1000 + int(r["position"]) + 1, kind=str(r["kind"]), title=str(r["title"])[:200],
            min_score=float(r["min_evidence_score"]), requires_approval=bool(r["requires_human_approval"]))

    for r in rows.get("partner_candidates", []):
        try:
            tags = [str(t)[:40] for t in json.loads(r.get("tags_json") or "[]")][:12]
        except ValueError:
            tags = []
        basis = str(r.get("contact_basis") or "unknown")
        record("partners@v1", "partner", r["id"], partner_id=stable_id("partner", str(r["name"]).casefold()))(
            iso_ms(r.get("discovered_at") or r.get("created_at")), "partner_added", name=str(r["name"])[:120],
            tags=tags, followers=int(r["follower_count"]) if r.get("follower_count") is not None else None,
            basis=basis if basis in _BASIS else "unknown", contact=str(r.get("contact_value") or "")[:200],
            competitor=bool(r.get("competitor")),
        )

    for r in rows.get("business_publications", []):
        emit = record("business_admin@v1", "pub", r["id"], pub_id=stable_id("pub", r["id"]))
        ts = iso_ms(r.get("created_at"))
        emit(ts, "pub_draft", at_ms=ts, channel=str(r.get("channel") or "telegram"),
             title=str(r["title"])[:publications.MAX_TITLE], body=str(r["body"])[:publications.MAX_BODY])
        status = "retired" if r.get("retired_at") else str(r.get("status") or "draft")
        if status == "draft":
            continue
        if status == "scheduled" and r.get("scheduled_at"):
            step, at, suffix = "pub_scheduled", iso_ms(r["scheduled_at"]), "sched"
        elif status == "published":
            step, at, suffix = "pub_published", iso_ms(r.get("published_at"), ts), "pub"
        elif status in {"cancelled", "failed"}:
            step, at, suffix = "pub_" + status, iso_ms(r.get("failed_at") or r.get("updated_at"), ts), status
        else:
            step, at, suffix = "pub_retired", iso_ms(r.get("retired_at"), ts), "ret"
        emit(ts + 1, step, ":" + suffix, at_ms=at, **({"failure_reason": str(r.get("failure_reason") or "")[:500]} if status == "failed" else {}))

    for r in rows.get("business_members", []):
        role = ROLE_MAP.get(str(r["role"]), "" if r["role"] == "owner" else str(r["role"]))
        if not role:
            skipped["business_members:owner_is_tenant"] += 1
            continue
        record("admin_role_set", "member", r["id"])(
            iso_ms(r.get("created_at")), None, admin_id=owner_user_id, target_user_id=str(r["user_id"]),
            role=role, enabled=str(r.get("status")) == "active",
        )

    return sorted(out, key=lambda f: f.timestamp_ms), dict(skipped)


def plan(facts: list[Fact], *, iter_events: Callable[..., Iterable[Mapping[str, Any]]] | None, tenant_id: str, payment_rows: Iterable[Mapping[str, Any]] = (), deferred_leads: Mapping[str, str] | None = None) -> list[Fact]:
    """Preflight collisions and previously imported evidence before any write."""
    expected = {(f.event_type, f.import_ref): f for f in facts}
    if len(expected) != len(facts):
        raise ValueError("duplicate donor import references")
    pending = dict(expected)
    def entity_key(et, payload):
        return (et, payload.get("business_id"), payload.get("slot_id") if et == "bookings@v1" else payload.get("payment_id"))
    openings = {}
    for f in facts:
        if f.payload.get("step") in {"slot_opened", "payment_recorded"}:
            key = entity_key(f.event_type, f.payload)
            if key in openings:
                raise ValueError("multiple donor appointments collide in the target calendar" if key[0] == "bookings@v1" else "donor payment references collide")
            openings[key] = f
    blocked = {f"pay:{r['id']}" for r in payment_rows} - {ref for et, ref in expected if et == "business_admin@v1"}
    blocked_leads = {f"lead:{lid}" for lid in (deferred_leads or {})}
    collisions = set()
    # Read the actual scoped calendar, not just imported references. Pending
    # historical facts are replayed in the same order as the live read model.
    booking_history: dict[str | None, list[tuple[int, dict[str, Any]]]] = {}
    if iter_events:
        for et in {f.event_type for f in facts} | ({"business_admin@v1"} if blocked else set()) | ({"sales_pipeline@v1"} if blocked_leads else set()):
            for ev in iter_events(tenant_id=tenant_id, start_ms=0, end_ms=None, event_type=et):
                payload = ev.get("payload") or {}
                key = (et, str(payload.get("import_ref") or ""))
                if et == "bookings@v1":
                    booking_history.setdefault(payload.get("business_id"), []).append((int(ev["timestamp_ms"]), dict(payload)))
                if et == "business_admin@v1" and key[1] in blocked:
                    raise ValueError("donor payment conflict: prior import now lacks admissible evidence")
                if et == "sales_pipeline@v1" and key[1] in blocked_leads:
                    raise ValueError("donor sales opportunity conflict: prior link now requires reconciliation")
                if (f := expected.get(key)) is not None:
                    if dict(ev) != to_event(f, tenant_id=tenant_id) or key not in pending:
                        raise ValueError(f"donor import conflict: {f.import_ref}; existing evidence cannot be rebound or overwritten")
                    pending.pop(key)
                elif et in {"bookings@v1", "business_admin@v1"}:
                    ekey = entity_key(et, payload)
                    if payload.get("step") == "booking_customer_linked" and ekey in openings:
                        raise ValueError("donor booking identity conflict: prior verified link is no longer available")
                    collisions.add(ekey)
                    collisions.update((et, payload.get("business_id"), item.get("slot_id"))
                                      for item in (*payload.get("sessions", []), *payload.get("changes", [])))
    for key in collisions & openings.keys():
        f = openings[key]
        if (f.event_type, f.import_ref) in pending:
            raise ValueError("donor appointment conflicts with existing target calendar" if key[0] == "bookings@v1" else "donor payment reference collides with existing target evidence")
    affected: dict[str | None, set[str]] = {}
    before = {business: bookings.replay([p for _, p in sorted(history, key=lambda row: row[0])])
              for business, history in booking_history.items()}
    for f in pending.values():
        if f.event_type != "bookings@v1":
            continue
        _, business, sid = entity_key(f.event_type, f.payload)
        # Importing a late identity or state fact behind live cancellation,
        # rescheduling, or reminder evidence could retroactively alter replay.
        # Require explicit reconciliation instead of rewriting that history.
        if (f.event_type, business, sid) in collisions:
            raise ValueError("donor appointment conflicts with existing target calendar: live history requires reconciliation")
        affected.setdefault(business, set()).add(sid)
        booking_history.setdefault(business, []).append((f.timestamp_ms, f.payload))
    for business, slots in affected.items():
        history = sorted(booking_history[business], key=lambda row: row[0])
        after = bookings.replay([p for _, p in history])
        # Historical insertion may make a later valid live "booked" fact fail
        # replay, hiding its reservation rather than creating a visible overlap.
        if any(after.get(sid) != slot for sid, slot in before.get(business, {}).items() if sid not in slots):
            raise ValueError("donor booking interval conflict: import would change existing target calendar")
        bookings.validate_imported_calendar(after, slots)
    return list(pending.values())


def to_event(fact: Fact, *, tenant_id: str) -> dict[str, Any]:
    return {
        "event_id": fact.event_id, "tenant_id": tenant_id, "user_id": fact.user_id,
        "source": SOURCE, "event_type": fact.event_type, "timestamp_ms": fact.timestamp_ms,
        "decision_id": None, "correlation_id": f"{SOURCE}:{fact.import_ref}", "payload": fact.payload,
    }
