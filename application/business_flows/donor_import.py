"""ClientPlatform DB -> BusinessAIOS flow facts (pure mapping for the migration tool).

Each donor row becomes the same fact the live command would have recorded
(``/add_slot``, ``/price``, ``/pay``, ``/lead_add``, ``/partner_add``, ``/post_add``,
``/role_add``), tagged with ``import_ref`` so re-running the import is a no-op.
Nothing here touches a database or the network; ``scripts/migration/donor_import.py``
reads the donor SQLite read-only and appends through the Event Store.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from application.business_flows import publications, sales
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
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return default
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def _tag(payload: dict[str, Any], ref: str) -> dict[str, Any]:
    return {**payload, "import_ref": ref}


Rows = Mapping[str, list[Mapping[str, Any]]]


def verified_customer_links(rows: Rows, *, store: Any, tenant_id: str, business_id: str) -> dict[str, tuple[str, str]]:
    from crm.customer_registry import CustomerRegistry

    active = {str(r["id"]) for r in rows.get("customers", []) if r.get("status") == "active"}
    owners, links = {}, {}
    for r in rows.get("customer_identities", []):
        cid, platform, subject = str(r["customer_id"]), str(r["platform"]), str(r.get("external_subject") or "")
        if cid not in active or r.get("status") != "active" or platform not in {"telegram", "vk", "max"} or not subject:
            continue
        owner = CustomerRegistry.active_identity_owner(store, tenant_id=tenant_id, business_id=business_id, channel=platform, external_subject=subject)
        if owner and owners.setdefault(cid, owner) != owner:
            raise ValueError("donor identities resolve to different target customers")
        if (owner and platform == "telegram" and subject.isascii() and subject.isdecimal() and not subject.startswith("0")
                and links.setdefault(cid, (owner, subject)) != (owner, subject)):
            raise ValueError("ambiguous donor Telegram booking identity")
    if len(set(links.values())) != len(links):
        raise ValueError("multiple donor customers share a target booking identity")
    return links


def build_facts(rows: Rows, *, owner_user_id: str, target_business_id: str = "", source_business_id: str = "", customer_links: Mapping[str, tuple[str, str]] | None = None) -> tuple[list[Fact], dict[str, int]]:
    """Return facts oldest-first plus a count of skipped donor rows per table (with reason keys)."""
    out: list[Fact] = []
    skipped: dict[str, int] = {}

    def skip(key: str) -> None:
        skipped[key] = skipped.get(key, 0) + 1

    def add(event_type: str, ts: int, payload: dict[str, Any], ref: str, user: str = owner_user_id) -> None:
        if target_business_id:
            if event_type not in scoped_flow_events() and not (event_type == "business_admin@v1" and str(payload.get("step")).startswith("pub_")):
                skip(f"{event_type}:{payload.get('step', 'role')}:scoped_owner_or_identity_required")
                return
            payload = {**payload, "business_id": target_business_id, "import_source_business_id": source_business_id}
        out.append(Fact(event_type, str(user), ts, _tag(payload, ref)))

    def record(event_type: str, prefix: str, donor_id: object, **identity):
        def emit(ts: int, step: str | None, suffix: str = "", user: str = owner_user_id, **fields):
            add(event_type, ts, {**identity, **({"step": step} if step else {}), **fields}, f"{prefix}:{donor_id}{suffix}", user)
        return emit

    offerings = {str(r["id"]): str(r["title"])[:120] for r in rows.get("business_offerings", [])}
    customers = {str(r["id"]): str(r.get("display_name") or "") for r in rows.get("customers", [])}

    for r in rows.get("business_offering_prices", []):
        title = offerings.get(str(r["offering_id"]))
        if not title or r.get("status") != "active":
            skip("business_offering_prices:archived_or_unknown_offering")
            continue
        record("business_admin@v1", "price", r["id"])(iso_ms(r.get("created_at")), "price_set", offering=title,
            amount_minor=int(r["amount_minor"]), currency=str(r["currency"]).upper())

    for r in rows.get("booking_slots", []):
        start = iso_ms(r.get("starts_at"))
        title = offerings.get(str(r["offering_id"]), "Встреча")
        if not start:
            skip("booking_slots:bad_start")
            continue
        sid = stable_id("slot", start, title)
        ts = iso_ms(r.get("created_at"), start)
        emit = record("bookings@v1", "slot", r["id"], slot_id=sid)
        emit(ts, "slot_opened", title=title, starts_at_ms=start, duration_min=int(r.get("duration_minutes") or 60))
        status = str(r.get("status") or "open")
        if status == "booked" and r.get("booked_customer_id"):
            cust = f"cp:{r['booked_customer_id']}"
            booked_at = iso_ms(r.get("booked_at"), ts)
            emit(booked_at, "booked", ":booked", cust, customer_id=cust)
            if target_business_id and (link := (customer_links or {}).get(str(r["booked_customer_id"]))):
                emit(booked_at + 1, "booking_customer_linked", ":identity", expected_customer_id=cust, customer_id=link[1], crm_customer_id=link[0])
        elif status in ("closed", "cancelled"):
            emit(iso_ms(r.get("cancelled_at") or r.get("updated_at"), ts), "slot_closed", ":closed")

    for r in rows.get("business_payments", []):
        title = offerings.get(str(r.get("offering_id") or ""), "") or str(r.get("note") or "Оплата")[:120]
        ref = str(r.get("external_reference") or r["id"])[:120]
        pid = stable_id("pay", ref.casefold())
        ts = iso_ms(r.get("paid_at") or r.get("created_at"))
        emit = record("business_admin@v1", "pay", r["id"], payment_id=pid)
        amount = int(r["amount_minor"])
        emit(ts, "payment_recorded", offering=title, amount_minor=amount, currency=str(r["currency"]).upper(), reference=ref)
        if str(r.get("status")) == "refunded":
            emit(iso_ms(r.get("refunded_at"), ts), "payment_refunded", ":refund",
                 refund_id=stable_id("refund", r["id"]), amount_minor=amount)

    for r in rows.get("clientplatform_sales_leads", []):
        stage = str(r.get("stage") or "new")
        if stage not in LEAD_STAGE:
            skip("clientplatform_sales_leads:unknown_stage")
            continue
        name = (customers.get(str(r["customer_id"])) or f"Клиент {str(r['customer_id'])[:8]}")[:80]
        source = str(r.get("source_kind") or "")[:60]
        lid = stable_id("lead", f"{name.casefold()}#{r['id']}", source.casefold())
        ts = iso_ms(r.get("created_at"))
        emit = record("sales_pipeline@v1", "lead", r["id"], lead_id=lid)
        emit(ts, "lead_added", name=name, source=source)
        cur = "discovered"
        for i, ev in enumerate(LEAD_STAGE[stage]):
            cur = sales.reduce(sales.Stage(cur), ev).value
            emit(ts + i + 1, "lead_event", f":ev{i}", event=ev, stage=cur)
        if r.get("next_action") and r.get("due_at"):
            emit(ts + 50, "lead_next", ":next", text=str(r["next_action"])[:200], due_ms=iso_ms(r["due_at"]))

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
            skip("business_members:owner_is_tenant")
            continue
        record("admin_role_set", "member", r["id"])(
            iso_ms(r.get("created_at")), None, admin_id=owner_user_id, target_user_id=str(r["user_id"]),
            role=role, enabled=str(r.get("status")) == "active",
        )

    out.sort(key=lambda f: f.timestamp_ms)
    return out, skipped


def plan(facts: list[Fact], *, iter_events: Callable[..., Iterable[Mapping[str, Any]]] | None, tenant_id: str) -> list[Fact]:
    """Never claim that a different destination or changed donor row was imported."""
    expected = {(f.event_type, f.import_ref): f for f in facts}
    if len(expected) != len(facts):
        raise ValueError("duplicate donor import references")
    pending = dict(expected)
    def slot_key(payload):
        return (payload.get("business_id"), payload.get("slot_id"))
    openings = {slot_key(f.payload): f for f in facts if f.payload.get("step") == "slot_opened"}
    if len(openings) != sum(f.payload.get("step") == "slot_opened" for f in facts):
        raise ValueError("multiple donor appointments collide in the target calendar")
    collisions = set()
    if iter_events:
        for et in set(f.event_type for f in facts):
            for ev in iter_events(tenant_id=tenant_id, start_ms=0, end_ms=None, event_type=et):
                payload = ev.get("payload") or {}
                key = (et, str(payload.get("import_ref") or ""))
                if (f := expected.get(key)) is not None:
                    if dict(ev) != to_event(f, tenant_id=tenant_id) or key not in pending:
                        raise ValueError(f"donor import conflict: {f.import_ref}; existing evidence cannot be rebound or overwritten")
                    pending.pop(key)
                elif et == "bookings@v1":
                    if payload.get("step") == "booking_customer_linked" and slot_key(payload) in openings:
                        raise ValueError("donor booking identity conflict: prior verified link is no longer available")
                    collisions.add(slot_key(payload))
                    collisions.update((payload.get("business_id"), item.get("slot_id")) for item in payload.get("sessions", []))
    if any((f.event_type, f.import_ref) in pending for key, f in openings.items() if key in collisions):
        raise ValueError("donor appointment conflicts with existing target calendar")
    return list(pending.values())


def to_event(fact: Fact, *, tenant_id: str) -> dict[str, Any]:
    return {
        "event_id": fact.event_id,
        "tenant_id": tenant_id,
        "user_id": fact.user_id,
        "source": SOURCE,
        "event_type": fact.event_type,
        "timestamp_ms": fact.timestamp_ms,
        "decision_id": None,
        "correlation_id": f"{SOURCE}:{fact.import_ref}",
        "payload": fact.payload,
    }
