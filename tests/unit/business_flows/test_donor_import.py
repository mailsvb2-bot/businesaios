import argparse
import sqlite3

import pytest

from application.business_flows import admin as ad
from application.business_flows import bookings as bk
from application.business_flows import event_notifications as booking_delivery
from application.business_flows import partners as pt
from application.business_flows import publications as pb
from application.business_flows import sales as sl
from application.business_flows.projection import flow_payloads
from core.admin import roles_read_model as rr
from scripts.migration import donor_import as tool

SCHEMA = {
    "business_offerings": "id, business_id, title, status",
    "customers": "id, business_id, display_name",
    "business_offering_prices": "id, business_id, offering_id, amount_minor, currency, status, created_at",
    "booking_slots": "id, business_id, offering_id, starts_at, duration_minutes, status, booked_customer_id, created_at, booked_at, cancelled_at, updated_at",
    "business_payments": "id, business_id, amount_minor, currency, status, external_reference, note, created_at, paid_at, refunded_at",
    "clientplatform_sales_leads": "id, business_id, customer_id, source_kind, stage, next_action, due_at, created_at",
    "partner_candidates": "id, business_id, name, tags_json, follower_count, contact_basis, contact_value, competitor, created_at",
    "business_publications": "id, business_id, channel, title, body, status, created_at, scheduled_at, published_at",
    "business_members": "id, business_id, user_id, role, status, created_at",
}
ROWS = {
    "business_offerings": [("o1", "B", "Разбор", "active"), ("o9", "OTHER", "Чужое", "active")],
    "customers": [("c1", "B", "Анна")],
    "business_offering_prices": [("p1", "B", "o1", 150000, "rub", "active", "2026-01-01T10:00:00+00:00")],
    "booking_slots": [
        (
            "s1",
            "B",
            "o1",
            "2027-02-01T12:00:00+00:00",
            60,
            "booked",
            "c1",
            "2026-01-02T00:00:00Z",
            "2026-01-03T00:00:00Z",
            None,
            None,
        ),
        ("s2", "B", "o1", "2027-02-02T12:00:00+00:00", 30, "open", None, "2026-01-02T00:00:00Z", None, None, None),
    ],
    "business_payments": [
        (
            "pay1",
            "B",
            150000,
            "RUB",
            "refunded",
            "INV-7",
            "Разбор",
            "2026-01-04T00:00:00Z",
            "2026-01-04T00:00:00Z",
            "2026-01-05T00:00:00Z",
        )
    ],
    "clientplatform_sales_leads": [
        ("l1", "B", "c1", "telegram", "qualified", "Позвонить", "2027-01-01T09:00:00Z", "2026-01-06T00:00:00Z")
    ],
    "partner_candidates": [
        ("pc1", "B", "Йога-клуб", '["йога","спорт"]', 1200, "public", "@yoga", 0, "2026-01-07T00:00:00Z")
    ],
    "business_publications": [
        ("pub1", "B", "telegram", "Анонс", "Текст", "scheduled", "2026-01-08T00:00:00Z", "2027-03-01T10:00:00Z", None)
    ],
    "business_members": [
        ("m0", "B", 100, "owner", "active", "2026-01-01T00:00:00Z"),
        ("m1", "B", 200, "marketer", "active", "2026-01-09T00:00:00Z"),
    ],
}


def _donor(path):
    conn = sqlite3.connect(path)
    for t, cols in SCHEMA.items():
        conn.execute(f"CREATE TABLE {t} ({cols})")
        for row in ROWS.get(t, []):
            conn.execute(f"INSERT INTO {t} VALUES ({','.join('?' * len(row))})", row)
    conn.commit()
    conn.close()


def _args(donor, apply):
    return argparse.Namespace(donor=str(donor), business_id="B", tenant="t1", owner_user_id="100", apply=apply)


def test_dry_run_writes_nothing_and_apply_is_idempotent(tmp_path):
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    _donor(tmp_path / "cp.db")
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        dry = tool.run(_args(tmp_path / "cp.db", False), store=store)
        assert dry["mode"] == "dry-run" and not list(store.iter_events(tenant_id="t1", start_ms=0)) and dry["facts_total"] > 0
        assert dry["skipped"] == {"business_members:owner_is_tenant": 1}
        first = tool.run(_args(tmp_path / "cp.db", True), store=store)
        assert first["written"] == dry["facts_total"]
        again = tool.run(_args(tmp_path / "cp.db", True), store=store)
        assert again["written"] == 0 and again["already_imported"] == dry["facts_total"]

        def facts(et):
            return flow_payloads(store, tenant_id="t1", event_type=et)

        slots = sorted(bk.replay(facts("bookings@v1")).values(), key=lambda s: s.starts_at_ms)
        assert [(s.title, s.status, s.customer_id, s.duration_min) for s in slots] == [
            ("Разбор", "booked", "cp:c1", 60),
            ("Разбор", "open", "", 30),
        ]
        adm = ad.replay(facts("business_admin@v1"))
        assert adm.prices == {"Разбор": (150000, "RUB")}
        pay = next(iter(adm.payments.values()))
        assert pay.reference == "INV-7" and pay.refunded_minor == 150000
        lead = next(iter(sl.replay(facts("sales_pipeline@v1")).leads.values()))
        assert lead.name == "Анна" and lead.stage == sl.Stage.QUALIFIED and lead.next_action == "Позвонить"
        assert list(pt.replay(facts("partners@v1")).values())[0].tags == ("йога", "спорт")
        assert [p.status for p in pb.replay(facts("business_admin@v1")).values()] == ["scheduled"]
        assert rr.team_roles_snapshot(store, tenant_id="t1") == {"200": ["marketing"]}

def test_real_sqlite_event_store_roundtrip(tmp_path):
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    _donor(tmp_path / "cp.db")
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        n = tool.run(_args(tmp_path / "cp.db", True), store=store)["written"]
        assert n > 0 and tool.run(_args(tmp_path / "cp.db", True), store=store)["written"] == 0
        assert len(bk.replay(flow_payloads(store, tenant_id="t1", event_type="bookings@v1"))) == 2


def test_donor_is_opened_read_only(tmp_path):
    _donor(tmp_path / "cp.db")
    before = (tmp_path / "cp.db").read_bytes()
    tool.run(_args(tmp_path / "cp.db", False))
    assert (tmp_path / "cp.db").read_bytes() == before
    assert all(
        r["business_id"] == "B"
        for t in __import__("runtime.platform.donor_db_reader", fromlist=["x"])
        .read_donor(str(tmp_path / "cp.db"), "B")
        .values()
        for r in t
    )


def test_publication_import_preserves_180_character_title_and_full_text(tmp_path):
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    _donor(tmp_path / "cp.db")
    title, body = "Д" * 180, "Т" * 4000
    with sqlite3.connect(tmp_path / "cp.db") as conn:
        conn.execute("UPDATE business_publications SET title=?,body=?", (title, body))
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        tool.run(_args(tmp_path / "cp.db", True), store=store)
        publication, = pb.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1")).values()
        assert publication.title == title and publication.body == body and publication.status == "scheduled"


def test_scoped_donor_import_into_existing_business_preserves_owner_paths(tmp_path, monkeypatch):
    import pytest

    from application.organization import OrganizationRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "cp.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        for column in ("updated_at", "failed_at", "failure_reason", "retired_at"):
            conn.execute(f"ALTER TABLE business_publications ADD COLUMN {column}")
        for pid, status, reason in (("failed", "failed", "delivery rejected"), ("cancelled", "cancelled", None)):
            conn.execute("INSERT INTO business_publications (id,business_id,channel,title,body,status,created_at,updated_at,failure_reason) VALUES (?,?,?,?,?,?,?,?,?)",
                         (pid, "B", "vk", pid, "content", status, "2026-01-08T00:00:00Z", "2026-01-09T00:00:00Z", reason))
    original = donor.read_bytes()
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        reg = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
        for bid in ("target-a", "target-b"):
            reg.create(tenant_id="t1", business_id=bid, organization_id=bid, idempotency_key=bid, name=bid)
        monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
        monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
        monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
        monkeypatch.setenv("ADMIN_USER_IDS", "100")
        args = _args(donor, True)
        with pytest.raises(ValueError, match="target-business-id"):
            tool.run(args, store=store)
        args.target_business_id = "target-a"
        monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "0")
        with pytest.raises(ValueError, match="isolation"):
            tool.run(args, store=store)
        monkeypatch.setenv("BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "1")
        monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "0")
        with pytest.raises(ValueError, match="isolation"):
            tool.run(args, store=store)
        monkeypatch.setenv("BAI_SALES_BUSINESS_SCOPE_REQUIRED", "1")
        args.owner_user_id = "999"
        with pytest.raises(ValueError, match="owner"):
            tool.run(args, store=store)
        args.owner_user_id = "100"
        args.apply = False
        dry = tool.run(args, store=store)
        assert dry["target_verified"] and dry["facts_total"] > 0
        assert set(dry["skipped"]) >= {"business_admin@v1:price_set:scoped_owner_or_identity_required",
                                      "admin_role_set:role:scoped_owner_or_identity_required"}
        def facts(et, business="target-a"):
            return flow_payloads(store, tenant_id="t1", event_type=et, business_id=business)
        assert not facts("bookings@v1")
        args.apply = True
        assert tool.run(args, store=store)["written"] == dry["facts_total"]
        assert tool.run(args, store=store)["written"] == 0
        assert len(bk.replay(facts("bookings@v1"))) == 2
        assert not facts("bookings@v1", "target-b")
        assert len(sl.replay(facts("sales_pipeline@v1")).leads) == 1
        assert not facts("sales_pipeline@v1", "target-b")
        assert not flow_payloads(store, tenant_id="t1", event_type="admin_role_set")
        assert not ad.replay(facts("business_admin@v1")).payments
        pubs = pb.replay(facts("business_admin@v1"))
        by_title = {p.title: p for p in pubs.values()}
        assert by_title["failed"].status == "failed"
        assert by_title["failed"].failure_reason == "delivery rejected"
        assert by_title["cancelled"].status == "cancelled"
        assert not facts("business_admin@v1", "target-b")
        detail, _, _ = pb.handle("posts", by_title["failed"].pub_id, facts("business_admin@v1"), business_id="target-a", now_ms=0, tz="Europe/Moscow")
        assert "delivery rejected" in detail
        with pytest.raises(ValueError, match="cancelled"):
            pb.transition(pubs, "publish", by_title["cancelled"].pub_id, now_ms=1)
        assert pb.transition(pubs, "publish", by_title["failed"].pub_id, now_ms=1)["step"] == "pub_published"
        args.target_business_id = "target-b"
        with pytest.raises(ValueError, match="conflict"):
            tool.run(args, store=store)
        assert not facts("bookings@v1", "target-b")
        assert donor.read_bytes() == original
        args.target_business_id = "target-a"
        with sqlite3.connect(donor) as conn:
            conn.execute("UPDATE business_publications SET body='changed' WHERE id='failed'")
        with pytest.raises(ValueError, match="conflict"):
            tool.run(args, store=store)
        assert pb.replay(facts("business_admin@v1"))[by_title["failed"].pub_id].body == "content"


def test_import_refuses_to_mutate_existing_calendar_or_duplicate_donor_slots(tmp_path):
    import pytest

    from application.business_flows import donor_import as ci
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "cp.db"
    _donor(donor)
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        facts, _ = ci.build_facts(tool.read_donor(str(donor), "B"), owner_user_id="100")
        opening = next(f for f in facts if f.payload["step"] == "slot_opened")
        existing = ci.to_event(opening, tenant_id="t1")
        existing.update(event_id="existing-live-slot", source="telegram")
        existing["payload"] = {k: v for k, v in opening.payload.items() if k != "import_ref"}
        store.append_event(existing)
        with pytest.raises(ValueError, match="existing target calendar"):
            tool.run(_args(donor, True), store=store)
        assert len(bk.replay(flow_payloads(store, tenant_id="t1", event_type="bookings@v1"))) == 1
        assert not flow_payloads(store, tenant_id="t1", event_type="sales_pipeline@v1")
    with sqlite3.connect(donor) as conn:
        conn.execute("INSERT INTO booking_slots SELECT 'duplicate',business_id,offering_id,starts_at,duration_minutes,status,booked_customer_id,created_at,booked_at,cancelled_at,updated_at FROM booking_slots WHERE id='s1'")
    with pytest.raises(ValueError, match="multiple donor appointments"):
        tool.run(_args(donor, False))


@pytest.mark.parametrize("archive", [False, True])
def test_verified_donor_booking_reaches_real_scoped_customer_handler(tmp_path, monkeypatch, archive):
    import pytest

    from application.organization import OrganizationRegistry
    from crm.customer_registry import CustomerRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from security.secret_vault import InMemorySecretVault
    from tests.unit.p5.test_p5_5_business_role_bindings import ENV, Effects

    donor = tmp_path / "cp.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        conn.execute("ALTER TABLE customers ADD COLUMN status")
        conn.execute("UPDATE customers SET status='active'")
        conn.execute("CREATE TABLE customer_identities (id,business_id,customer_id,platform,external_subject,status)")
        conn.executemany("INSERT INTO customer_identities VALUES (?,?,?,?,?,?)", [
            ("i1","B","c1","telegram","123456789","active"),
            ("i2","B","c1","telegram","987654321","revoked"),
            ("i3","OTHER","c1","telegram","777777777","active"),
        ])
    for flag in ("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "BAI_SALES_BUSINESS_SCOPE_REQUIRED"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    args = _args(donor, True)
    args.target_business_id = "target-a"
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        reg = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
        for bid in ("target-a", "target-b"):
            reg.create(tenant_id="t1", business_id=bid, organization_id=bid, idempotency_key=bid, name=bid)
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        crm = CustomerRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore(), pii_vault=InMemorySecretVault())
        other = crm.ensure_customer_identity(tenant_id="t1", business_id="target-b", channel="telegram", external_subject="123456789")
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        record = crm.ensure_customer_identity(tenant_id="t1", business_id="target-a", channel="telegram", external_subject="123456789")
        assert record.customer.customer_id != other.customer.customer_id
        args.apply = False
        assert tool.run(args, store=store)["verified_customer_links"] == 1
        def facts():
            return flow_payloads(store, tenant_id="t1", event_type="bookings@v1", business_id="target-a")
        assert any(p.get("customer_id") == "cp:c1" for p in facts())
        assert not any(p.get("step") == "booking_customer_linked" for p in facts())
        booked = next(s for s in bk.replay(facts()).values() if s.status == "booked")
        reminder_time = booked.starts_at_ms - 60 * 60_000
        assert not bk.due_reminders(bk.replay(facts()), now_ms=reminder_time, sent=set())
        args.apply = True
        assert tool.run(args, store=store)["written"] == 1
        assert tool.run(args, store=store)["written"] == 0
        link = next(p for p in facts() if p.get("step") == "booking_customer_linked")
        assert link["crm_customer_id"] == record.customer.customer_id
        assert link["customer_id"] == "123456789"

        def run(user, op="mine", arg="", business="target-a", now=1790000000000):
            fx = Effects()
            def record(**kw):
                from application.business_flows.projection import flow_rows
                from core.events.log import EventLog
                cursor = max((ts for ts, _ in flow_rows(store, tenant_id="t1", event_type="bookings@v1")), default=0)
                EventLog(store, tenant="t1").emit(**kw, source="test-tracking", timestamp_ms=cursor + 1)
                return {"ok": True}
            fx.track_event = record
            handle_bookings({"tenant_id":"t1","business_id":business,"user_id":user,"op":op,"arg":arg},
                            fx, ENV, event_store=store, now_ms=now)
            return fx.sent

        if archive:
            crm.archive_customer(tenant_id="t1", business_id="target-a", customer_id=record.customer.customer_id)
            before = facts()
            assert "Пока пусто" in run("123456789")[0]["text"]
            assert "Разбор" not in run("123456789", "link_channels", "1")[0]["text"]
            run("123456789", "cancel", "1")
            assert facts() == before and _calendar(store)[booked.slot_id].status == "booked"
            assert not any(m["user_id"] == "123456789" for m in run("100", "dispatch", now=reminder_time))
            moved = run("100", "reschedule_slot", "1 2027-02-01 16:00")
            assert not any(m["user_id"] == "123456789" for m in moved)
            assert "0 из 1" in moved[-1]["text"]
            updated = _calendar(store)[booked.slot_id]
            assert updated.status == "booked" and updated.starts_at_ms != booked.starts_at_ms
            return
        due = run("100", "dispatch", now=reminder_time)
        assert due[0]["user_id"] == "123456789"
        assert due[0]["track_payload"]["step"] == "reminder_sent"
        assert "Разбор" in run("123456789")[0]["text"]
        assert "Пока пусто" in run("987654321")[0]["text"]
        assert "Пока пусто" in run("123456789", business="target-b")[0]["text"]
        assert run("987654321", "cancel", "1")[0]["track_event_type"] is None
        cancel = run("123456789", "cancel", "1")[0]
        assert cancel["track_event_type"] is None
        assert any(p.get("step") == "booking_cancelled" and p.get("customer_id") == "123456789" for p in facts())
        assert any(p.get("step") == "booking_cancelled" and p.get("business_id") == "target-a" for p in facts())
        # Conflicting independently verified owners must not silently get merged.
        crm.ensure_customer_identity(tenant_id="t1", business_id="target-a", channel="vk", external_subject="456")
        with sqlite3.connect(donor) as conn:
            conn.execute("INSERT INTO customer_identities VALUES ('i4','B','c1','vk','456','active')")
        before = facts()
        with pytest.raises(ValueError, match="different target customers"):
            tool.run(args, store=store)
        assert facts() == before
        with sqlite3.connect(donor) as conn:
            conn.execute("UPDATE customer_identities SET status='revoked' WHERE id IN ('i1','i4')")
        with pytest.raises(ValueError, match="prior verified link"):
            tool.run(args, store=store)
        assert facts() == before


def test_migration_only_recognizes_confirmed_money_and_never_reopens_completed_visit(tmp_path):
    from types import SimpleNamespace

    import pytest

    from application.business_flows import cockpit_money
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "donor.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        for i, status in enumerate(("pending", "failed", "cancelled", "paid", "refunded")):
            conn.execute("INSERT INTO business_payments VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (f"p{i}", "B", 90000, "RUB", status, f"NOT-{i}", "Разбор",
                          "2026-02-01T00:00:00Z", None, None))
        conn.execute("INSERT INTO business_payments VALUES (?,?,?,?,?,?,?,?,?,?)",
                     ("paid", "B", 80000, "RUB", "paid", "OK-PAID", "Разбор",
                      "2026-02-01T00:00:00Z", "2026-02-01T00:00:00Z", None))
        conn.execute("UPDATE booking_slots SET status='completed' WHERE id='s1'")
    original = donor.read_bytes()
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        report = tool.run(_args(donor, False), store=store)
        assert sum(v for k, v in report["skipped"].items() if k.startswith("business_payments:")) == 5
        assert tool.run(_args(donor, True), store=store)["written"] == report["facts_total"]
        assert tool.run(_args(donor, True), store=store)["written"] == 0
        state = ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1"))
        assert {p.reference for p in state.payments.values()} == {"INV-7", "OK-PAID"}
        screen, _ = cockpit_money.screen("payments", (), SimpleNamespace(admin=state))
        assert "NOT-" not in screen and "800,00 ₽" in screen and "возвращено полностью" in screen
        assert ad.payment_summary(state)["RUB"]["net_minor"] == 80000
        slots = bk.replay(flow_payloads(store, tenant_id="t1", event_type="bookings@v1"))
        completed = next(s for s in slots.values() if s.customer_id == "cp:c1")
        assert completed.status == "closed"
        with pytest.raises(ValueError, match="slot_unavailable"):
            bk.book(slots, completed, customer_id="another", now_ms=completed.starts_at_ms-100000)
        assert not bk.due_reminders(slots, now_ms=completed.starts_at_ms-100000, sent=set())
    assert donor.read_bytes() == original


def test_import_rejects_conflicting_payment_references_before_any_write(tmp_path):
    import pytest

    from application.business_flows import donor_import as ci
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "donor.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        conn.execute("INSERT INTO business_payments SELECT 'collision',business_id,amount_minor,currency,status,'inv-7',note,created_at,paid_at,refunded_at FROM business_payments")
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        with pytest.raises(ValueError, match="payment.*collid"):
            tool.run(_args(donor, True), store=store)
        assert not flow_payloads(store, tenant_id="t1", event_type="bookings@v1")
        with sqlite3.connect(donor) as conn:
            conn.execute("DELETE FROM business_payments WHERE id='collision'")
        facts, _ = ci.build_facts(tool.read_donor(str(donor), "B"), owner_user_id="100")
        paid = next(f for f in facts if f.payload["step"] == "payment_recorded")
        event = ci.to_event(paid, tenant_id="t1")
        event.update(event_id="existing-payment", source="telegram")
        event["payload"] = {k:v for k,v in paid.payload.items() if k != "import_ref"}
        store.append_event(event)
        with pytest.raises(ValueError, match="payment.*collid"):
            tool.run(_args(donor, True), store=store)
        assert not flow_payloads(store, tenant_id="t1", event_type="bookings@v1")
        assert len(ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1")).payments) == 1


def test_modern_donor_money_requires_exact_outcome_and_refund_evidence(tmp_path):
    import hashlib

    import pytest

    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "donor.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        conn.execute("ALTER TABLE business_payments ADD COLUMN provider TEXT")
        conn.execute("ALTER TABLE business_payments ADD COLUMN customer_id TEXT")
        conn.execute("UPDATE business_payments SET provider='manual',customer_id='c1',note='legacy note'")
        conn.execute("CREATE TABLE business_payment_outcome_evidence (business_id, payment_id, operation, idempotency_key, outcome_event_id, offering_id, provider, external_reference)")
        conn.execute("CREATE TABLE business_outcome_events (id,business_id,outcome_type,occurred_at,source_type,source_id,customer_id,subject_ref,amount_minor INTEGER,currency,idempotency_key)")
        for operation, kind, day, reference in (
            ("paid", "order_paid", "04", "INV-7"),
            ("refund", "refund_recorded", "05", "RETURN-7"),
        ):
            conn.execute("INSERT INTO business_payment_outcome_evidence VALUES (?,?,?,?,?,?,?,?)",
                         ("B", "pay1", operation, operation, "out-"+operation, "o1", "manual", reference))
            key = "business-payment-"+operation+":"+hashlib.sha256(operation.encode()).hexdigest()
            conn.execute("INSERT INTO business_outcome_events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         ("out-"+operation, "B", kind, f"2026-01-{day}T00:00:00Z", "business_payment",
                          "pay1", "c1", "business_offering:o1", 150000, "RUB", key))
        # One paid row with no canonical proof; no anonymous credit may appear.
        conn.execute("INSERT INTO business_payments SELECT 'no-proof',business_id,amount_minor,currency,'paid','NO-PROOF',note,created_at,paid_at,NULL,provider,customer_id FROM business_payments WHERE id='pay1'")
        # A foreign outcome with the same ID cannot satisfy the scoped evidence.
        conn.execute("INSERT INTO business_outcome_events SELECT id,'OTHER',outcome_type,occurred_at,source_type,source_id,customer_id,subject_ref,amount_minor,currency,idempotency_key FROM business_outcome_events WHERE id='out-paid'")
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        report = tool.run(_args(donor, False), store=store)
        assert report["payment_evidence_mode"] == "canonical_outcome"
        assert report["skipped"]["business_payments:canonical_outcome_missing_or_mismatch"] == 1
        tool.run(_args(donor, True), store=store)
        state = ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1"))
        payment, = state.payments.values()
        assert payment.reference == "INV-7" and payment.offering == "Разбор"
        assert payment.refunded_minor == 150000 and payment.remaining_minor == 0
        assert tool.run(_args(donor, True), store=store)["written"] == 0
        with sqlite3.connect(donor) as conn:
            conn.execute("UPDATE business_outcome_events SET amount_minor=1 WHERE business_id='B' AND id='out-refund'")
        assert ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1")).payments == state.payments
        with pytest.raises(ValueError, match="prior import now lacks admissible evidence"):
            tool.run(_args(donor, True), store=store)
        assert ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1")).payments == state.payments
    # Fresh target sees no payment at all when one half of a refunded payment is contradictory.
    with SqliteEventStore(str(tmp_path / "fresh.db")) as store:
        report = tool.run(_args(donor, True), store=store)
        assert report["skipped"]["business_payments:canonical_outcome_missing_or_mismatch"] == 2
        assert not ad.replay(flow_payloads(store, tenant_id="t1", event_type="business_admin@v1")).payments


def _cutover_fixture(donor, monkeypatch, store):
    from application.organization import OrganizationRegistry
    from crm.customer_registry import CustomerRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from security.secret_vault import InMemorySecretVault

    _donor(donor)
    with sqlite3.connect(donor) as conn:
        conn.execute("ALTER TABLE customers ADD COLUMN status")
        conn.execute("UPDATE customers SET status='active'")
        conn.execute("CREATE TABLE customer_identities (id,business_id,customer_id,platform,external_subject,status)")
        conn.execute("INSERT INTO customer_identities VALUES ('i1','B','c1','telegram','123456789','active')")
    for flag in ("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "BAI_SALES_BUSINESS_SCOPE_REQUIRED"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    reg = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
    for bid in ("target-a", "target-b"):
        reg.create(tenant_id="t1", business_id=bid, organization_id=bid, idempotency_key=bid, name=bid)
    crm = CustomerRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore(), pii_vault=InMemorySecretVault())
    args = _args(donor, True)
    args.target_business_id = "target-a"
    return args, crm


def _booking_write(store, bid, ts, payload):
    store.append_event({
        "event_id": f"live:{bid}:{ts}:{payload['step']}", "tenant_id": "t1",
        "user_id": "100", "source": "telegram", "event_type": "bookings@v1",
        "timestamp_ms": ts, "decision_id": None, "correlation_id": "live",
        "payload": {**payload, "business_id": bid},
    })


def _calendar(store, bid="target-a"):
    return bk.replay(flow_payloads(store, tenant_id="t1", event_type="bookings@v1", business_id=bid))


def test_calendar_cutover_rejects_overlap_and_preserves_live_history(tmp_path, monkeypatch):
    import pytest

    from application.business_flows import donor_import as ci
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor = tmp_path / "source.db"
    with SqliteEventStore(str(tmp_path / "target.db")) as store:
        args, crm = _cutover_fixture(donor, monkeypatch, store)
        original = donor.read_bytes()
        starts = ci.iso_ms("2027-02-01T12:30:00Z")
        now = ci.iso_ms("2026-12-01T12:00:00Z")
        for bid in ("target-a", "target-b"):
            _booking_write(store, bid, now, {"step": "slot_opened", "slot_id": "native", "title": "Существующая", "starts_at_ms": starts, "duration_min": 60})
            slots = _calendar(store, bid)
            _booking_write(store, bid, now + 1, bk.book(slots, slots["native"], customer_id="123456789", now_ms=now))
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        imported = next(s for s in _calendar(store).values() if s.customer_id == "cp:c1")
        crm.ensure_customer_identity(tenant_id="t1", business_id="target-a", channel="telegram", external_subject="123456789")
        before = _calendar(store)
        for apply in (False, True):
            args.apply = apply
            with pytest.raises(ValueError, match="interval conflict"):
                tool.run(args, store=store)
            assert _calendar(store) == before
        assert donor.read_bytes() == original
        assert _calendar(store, "target-b")["native"].status == "booked"
        # Late replay must not silently erase the revision of the live claim.
        _booking_write(store, "target-a", now + 2, bk.cancel(before["native"], customer_id="123456789", now_ms=now))
        cancelled = _calendar(store)["native"]
        with pytest.raises(ValueError, match="interval conflict"):
            tool.run(args, store=store)
        assert _calendar(store)["native"] == cancelled
        assert _calendar(store)[imported.slot_id].customer_id == "cp:c1"
        assert _calendar(store, "target-b")["native"].status == "booked"


def test_late_identity_link_cannot_resurrect_cancelled_imported_booking(tmp_path, monkeypatch):
    import pytest

    from application.business_flows import donor_import as ci
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    with SqliteEventStore(str(tmp_path / "target.db")) as store:
        args, crm = _cutover_fixture(tmp_path / "source.db", monkeypatch, store)
        tool.run(args, store=store)
        imported = next(s for s in _calendar(store).values() if s.customer_id == "cp:c1")
        now = ci.iso_ms("2026-12-01T12:00:00Z")
        _booking_write(store, "target-a", now, bk.cancel(imported, customer_id="cp:c1", now_ms=now))
        assert _calendar(store)[imported.slot_id].status == "open"
        crm.ensure_customer_identity(tenant_id="t1", business_id="target-a", channel="telegram", external_subject="123456789")
        with pytest.raises(ValueError, match="live history requires reconciliation"):
            tool.run(args, store=store)
        assert _calendar(store)[imported.slot_id].status == "open"


def test_cutover_writer_reservation_and_atomic_rollback_then_retry(tmp_path, monkeypatch, capsys):
    import json

    import pytest

    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    donor, event_db = tmp_path / "source.db", tmp_path / "target.db"
    _donor(donor)
    source_bytes = donor.read_bytes()
    with SqliteEventStore(str(event_db)) as store, sqlite3.connect(event_db, timeout=0) as observer:
        original = store.append_event
        calls = 0

        def fail_third(event, *, commit=True):
            nonlocal calls
            calls += 1
            # A separate runtime connection cannot write while preflight and
            # canonical append share the reservation, and sees no partial data.
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                observer.execute("BEGIN IMMEDIATE")
            assert observer.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
            original(event, commit=commit)
            if calls == 3:
                raise RuntimeError("interrupted import")

        monkeypatch.setattr(store, "append_event", fail_third)
        args = _args(donor, True)
        with pytest.raises(RuntimeError, match="interrupted import"):
            tool.run(args, store=store)
        assert calls == 3
        assert not list(store.iter_events(tenant_id="t1", start_ms=0))
        assert observer.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        assert observer.execute("SELECT last_seq FROM event_append_sequence").fetchone()[0] == 0
        assert donor.read_bytes() == source_bytes
        observer.execute("BEGIN IMMEDIATE")
        observer.rollback()
        # Real command-line entrypoint retries after the failed transaction,
        # then idempotently returns zero on an identical second execution.
    argv = ["--donor", str(donor), "--business-id", "B", "--tenant", "t1",
            "--owner-user-id", "100", "--events-db", str(event_db), "--apply"]
    assert tool.main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["written"] > 0
    assert tool.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["written"] == 0
    assert donor.read_bytes() == source_bytes
    with SqliteEventStore(str(event_db)) as store:
        assert len(bk.replay(flow_payloads(store, tenant_id="t1", event_type="bookings@v1"))) == 2
        assert len(sl.replay(flow_payloads(store, tenant_id="t1", event_type="sales_pipeline@v1")).leads) == 1


def _native_donor_connection(donor, platform, account, *, status="active"):
    ctype = {"vk": "vk_community", "max": "max_personal_bot", "telegram": "telegram_managed_bot"}[platform]
    with sqlite3.connect(donor) as conn:
        conn.execute("DELETE FROM customer_identities")
        conn.execute("INSERT INTO customer_identities VALUES ('native-id','B','c1',?,'77','active')", (platform,))
        conn.execute("CREATE TABLE connections(id,business_id,platform,connection_type,external_account_id,status,credential_reference)")
        conn.execute("INSERT INTO connections VALUES ('conn','B',?,?,?,?, 'vault://synthetic-never-read')",
                     (platform, ctype, account, status))
        conn.execute("INSERT INTO connections VALUES ('other','OTHER',?,?,?,?,'vault://unrelated')",
                     (platform, ctype, "999", "active"))


def _native_record_contact(store, platform, account, business, *, subject="77"):
    from types import SimpleNamespace

    from core.events.log import EventLog
    from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
    from tests.unit.p5.test_p5_5_business_role_bindings import Effects

    effects = Effects()
    correlation = f"verified-inbound-{platform}-{account}-{business}-{subject}"
    env = SimpleNamespace(decision=SimpleNamespace(decision_id=f"d-{correlation}", correlation_id=correlation))

    def track(**kw):
        EventLog(store, tenant="t1").emit(**kw, source="tracking", timestamp_ms=1790000000000)
        return {"ok": True}

    effects.track_event = track
    if platform == "telegram":
        # Telegram's real effect records business facts only after an accepted
        # reply. Keep the actual tracker/provenance; replace transport with a
        # synthetic accepted send and freeze its event timestamp.
        from runtime._internal.effects_actions.telegram.messaging_parts.tracking import track_business_event

        event_log = SimpleNamespace(emit=lambda **kw: EventLog(store, tenant="t1").emit(timestamp_ms=1790000000000, **kw))
        send = effects.send_message

        def accepted_send(**kw):
            result = send(**kw)
            track_business_event(SimpleNamespace(event_log=event_log), user_id=kw["user_id"], decision_id=kw["decision_id"],
                                 correlation_id=kw["correlation_id"], track_event_type=kw["track_event_type"], track_payload=kw["track_payload"])
            return result
        effects.send_message = accepted_send
    # This is the production sales action receiving verified webhook metadata;
    # the fixture replaces the signed provider ingress with synthetic values.
    result = handle_sales_pipeline({"tenant_id": "t1", "business_id": business, "user_id": subject,
                                    "op": "inbound", "channel": platform, "provider_account_id": account,
                                    "chat_id": subject if platform in ("vk", "telegram") else "700", "arg": "Запись"},
                                   effects, env, event_store=store)
    assert result["ok"] and (len(effects.sent) == 1 if platform == "telegram" else not effects.sent)


@pytest.mark.parametrize("platform,account", [("vk", "900"), ("max", "901")])
@pytest.mark.parametrize("archive", [False, True])
def test_native_clientplatform_cutover_requires_same_verified_bot_and_client(tmp_path, monkeypatch, platform, account, archive):
    from core.events.log import EventLog
    from core.policies.telegram.unified_policy import UnifiedTelegramPolicyV3
    from runtime.handler_impl.domains.business_flow_ops import handle_bookings
    from runtime.messaging.inbound_message import InboundMessage
    from runtime.messaging.inbound_to_world_state import map_inbound_to_world_state
    from runtime.platform.donor_db_reader import read_donor
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.unit.p5.test_p5_5_business_role_bindings import ENV, Effects

    donor = tmp_path / "source.db"
    with SqliteEventStore(str(tmp_path / "target.db")) as store:
        args, crm = _cutover_fixture(donor, monkeypatch, store)
        _native_donor_connection(donor, platform, account)
        source = read_donor(str(donor), "B")
        assert "credential_reference" not in source["connections"][0] and len(source["connections"]) == 1
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        imported = next(s for s in _calendar(store).values() if s.customer_id == "cp:c1")
        for business in ("target-a", "target-b"):
            crm.ensure_customer_identity(tenant_id="t1", business_id=business, channel=platform, external_subject="77")
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        _native_record_contact(store, platform, account, "target-b")
        _native_record_contact(store, platform, "999", "target-a")
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        _native_record_contact(store, platform, account, "target-a")

        # A second active donor bot would make the source route ambiguous.
        with sqlite3.connect(donor) as conn:
            conn.execute("INSERT INTO connections SELECT 'second',business_id,platform,connection_type,'999',status,credential_reference FROM connections WHERE id='conn'")
        assert tool.run(args, store=store)["verified_customer_links"] == 0
        with sqlite3.connect(donor) as conn:
            conn.execute("DELETE FROM connections WHERE id='second'")
        original = donor.read_bytes()

        args.apply = False
        assert tool.run(args, store=store)["verified_customer_links"] == 1
        assert _calendar(store)[imported.slot_id].customer_id == "cp:c1"
        args.apply = True
        assert tool.run(args, store=store)["written"] == 1
        assert tool.run(args, store=store)["written"] == 0
        assert _calendar(store)[imported.slot_id].customer_id == f"{platform}:{account}:77"
        assert not _calendar(store, "target-b")

        def visit(command, *, current_account=account, business="target-a", user="77"):
            message = InboundMessage(tenant_id="t1", user_id=user, channel=platform, text=command,
                                     transport_message_id="m-1", metadata={"chat_id": user if platform == "vk" else "700"},
                                     verified_business_id=business, verified_provider_account_id=current_account)
            act = UnifiedTelegramPolicyV3().propose(map_inbound_to_world_state(message))
            assert act.action == "bookings@v1"
            effects = Effects()

            def track(**kw):
                EventLog(store, tenant="t1").emit(**kw, source="tracking", timestamp_ms=1790000000001)
                return {"ok": True}

            effects.track_event = track
            result = handle_bookings({"tenant_id": "t1", **act.payload}, effects, ENV,
                                     event_store=store, now_ms=1790000000000)
            return result, effects.sent

        assert "Разбор" in visit("/my_bookings")[1][0]["text"]
        # The canonical reminder path queues to the exact existing provider
        # account and never treats queue admission as a delivered reminder.
        from runtime.business_autonomy import provider_sync_history

        history = provider_sync_history.ProviderSyncHistory(store=provider_sync_history.InMemoryProviderSyncHistoryStore())
        monkeypatch.setattr(provider_sync_history, "ProviderSyncHistory", lambda: history)
        due_at = imported.starts_at_ms - 60 * 60_000
        dispatcher = Effects()
        handle_bookings({"tenant_id": "t1", "business_id": "target-a", "user_id": "100", "op": "dispatch"},
                        dispatcher, ENV, event_store=store, now_ms=due_at)
        reminder = next(m for m in dispatcher.sent if m.get("channel") == platform and m.get("user_id") == "77")
        assert reminder["track_event_type"] == "bookings@v1"  # existing receipt-bound delivery owner
        context = reminder["track_payload"]["_provider_booking_reminder"]
        native = reminder["track_payload"]["_provider_native"]
        assert native["provider_account_id"] == account
        coordinate = "peer_id" if platform == "vk" else "user_id"
        with monkeypatch.context() as patch:
            patch.setattr(booking_delivery.time, "time", lambda: due_at / 1000)
            booking_delivery.validate_approved_reminder(store, "t1", "target-a", platform+"_messaging",
                                         {coordinate: "77", "provider_account_id": account}, {**context, "recipient": "77"})
            with pytest.raises(RuntimeError, match="booking_reminder_no_longer_eligible"):
                booking_delivery.validate_approved_reminder(store, "t1", "target-a", platform+"_messaging",
                                             {coordinate: "77", "provider_account_id": "999"}, {**context, "recipient": "77"})
        assert not any(p.get("step") == "reminder_sent" for p in flow_payloads(store, tenant_id="t1", event_type="bookings@v1", business_id="target-a"))
        for wrong in ({"current_account": "999"}, {"business": "target-b"}, {"user": "78"}):
            assert "Пока пусто" in visit("/my_bookings", **wrong)[1][0]["text"]
        if archive:
            customer_id = crm.find_by_identity(tenant_id="t1", business_id="target-a", channel=platform, external_subject="77").customer.customer_id
            crm.archive_customer(tenant_id="t1", business_id="target-a", customer_id=customer_id)
            assert "Пока пусто" in visit("/my_bookings")[1][0]["text"]
            assert "Разбор" not in visit("/link_channels 1")[1][0]["text"]
            visit("/cancel_booking 1")
            assert _calendar(store)[imported.slot_id].status == "booked"
            dispatcher.sent.clear()
            handle_bookings({"tenant_id": "t1", "business_id": "target-a", "user_id": "100", "op": "dispatch"},
                            dispatcher, ENV, event_store=store, now_ms=due_at)
            assert not any(m.get("channel") == platform and m.get("user_id") == "77" for m in dispatcher.sent)
            with monkeypatch.context() as patch:
                patch.setattr(booking_delivery.time, "time", lambda: due_at / 1000)
                with pytest.raises(RuntimeError, match="booking_reminder_no_longer_eligible"):
                    booking_delivery.validate_approved_reminder(store, "t1", "target-a", platform+"_messaging",
                                                 {coordinate: "77", "provider_account_id": account}, {**context, "recipient": "77"})
            return
        assert visit("/cancel_booking 1")[0]["ok"]
        assert _calendar(store)[imported.slot_id].status == "open"
        assert "Пока пусто" in visit("/my_bookings")[1][0]["text"]
        # The importer never modifies the donor itself; the only edits above
        # are the explicitly synthetic ambiguity fixture.
        assert read_donor(str(donor), "B") == source
        assert donor.read_bytes() == original



def test_legacy_connection_metadata_cannot_break_the_existing_read_only_import(tmp_path):
    from runtime.platform.donor_db_reader import read_donor

    donor = tmp_path / "source.db"
    _donor(donor)
    with sqlite3.connect(donor) as conn:
        conn.execute("CREATE TABLE connections(id,business_id,credential_reference)")
        conn.execute("INSERT INTO connections VALUES ('old','B','vault://synthetic-never-read')")
    original = donor.read_bytes()
    rows = read_donor(str(donor), "B")
    assert "connections" not in rows
    assert rows["booking_slots"]
    assert donor.read_bytes() == original

@pytest.mark.parametrize("platform,account", [("vk", "900"), ("max", "901"), ("telegram", "902")])
def test_native_sales_cutover_preserves_history_on_exact_live_lead(tmp_path, monkeypatch, platform, account):
    from core.events.log import EventLog
    from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline
    from runtime.platform.donor_db_reader import read_donor
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from tests.unit.p5.test_p5_5_business_role_bindings import ENV, Effects

    donor = tmp_path / "source.db"
    with SqliteEventStore(str(tmp_path / "target.db")) as store:
        args, crm = _cutover_fixture(donor, monkeypatch, store)
        _native_donor_connection(donor, platform, account)
        with sqlite3.connect(donor) as conn:
            conn.execute("ALTER TABLE clientplatform_sales_leads ADD COLUMN opportunity_key")
            conn.execute("ALTER TABLE clientplatform_sales_leads ADD COLUMN source_ref")
            if platform == "telegram":
                opportunity, source_ref = "managed-bot:r1:telegram:77", "managed_bot:r1"
                table, account_col = "managed_bots", "external_bot_id"
            else:
                opportunity, source_ref = f"channel:{platform}:route:r1:77", f"{platform}:route:r1"
                table, account_col = "messenger_ingress_routes", "external_route_id"
            conn.execute("UPDATE clientplatform_sales_leads SET source_kind=?,opportunity_key=?,source_ref=? WHERE id='l1'",
                         (platform, opportunity, source_ref))
            conn.execute(f"CREATE TABLE {table}(id,business_id,connection_id,platform,{account_col},status,webhook_secret_reference)")
            conn.execute(f"INSERT INTO {table} VALUES ('r1','B','conn',?,?,'active','vault://synthetic-never-read')", (platform, account))
            conn.execute(f"INSERT INTO {table} VALUES ('foreign','OTHER','other',?,'999','active','secret://not-in-snapshot')", (platform,))
        source = read_donor(str(donor), "B")
        assert source[table] == [{"id": "r1", "business_id": "B", "connection_id": "conn",
                                  "platform": platform, account_col: account, "status": "active"}]
        original = donor.read_bytes()
        args.apply = False
        assert tool.run(args)["deferred_native_leads"] == 1
        args.apply = True
        first = tool.run(args,store=store)
        assert first["skipped"]["clientplatform_sales_leads:awaiting_verified_live_route"] == 1

        def state(business="target-a"):
            return sl.replay(flow_payloads(store,tenant_id="t1",event_type="sales_pipeline@v1",business_id=business))

        assert not state().leads
        for business in ("target-a","target-b"):
            crm.ensure_customer_identity(tenant_id="t1", business_id=business, channel=platform, external_subject="77")
        _native_record_contact(store, platform, account, "target-b")
        _native_record_contact(store, platform, "999", "target-a")
        assert tool.run(args,store=store)["verified_native_lead_links"] == 0
        _native_record_contact(store, platform, account,"target-a")
        lead = next(x for x in state().leads.values() if x.provider_account_id==account)
        log = EventLog(store,tenant="t1")
        for step, payload in (("lead_next",{"text":"Новый шаг владельца","due_ms":1900000000000}),
                              ("followup_optout",{})):
            log.emit(source="tracking",event_type="sales_pipeline@v1",user_id="100",timestamp_ms=1790000000002,
                     decision_id=f"owner-{step}",correlation_id=f"owner-{step}",
                     payload={"step":step,"lead_id":lead.lead_id,"business_id":"target-a","tenant_id":"t1",**payload})
        args.apply = False
        preview = tool.run(args,store=store)
        assert preview["verified_native_lead_links"] == 1
        assert preview["to_import"]["sales_pipeline@v1:lead_imported_context"] == 1
        assert not state().leads[lead.lead_id].imported_history
        args.apply = True
        before = len(state().leads)
        result = tool.run(args,store=store)
        assert result["verified_native_lead_links"] == 1
        assert tool.run(args,store=store)["written"] == 0
        current = state().leads[lead.lead_id]
        assert len(state().leads)==before
        assert current.stage==sl.Stage.ENGAGED and current.next_action=="Новый шаг владельца"
        assert current.followup_suppressed and not current.followup_id
        assert "История ClientPlatform" in current.imported_history and "Позвонить" in current.imported_history and "квалифицирован" in current.imported_history
        assert not any(x.imported_history for x in state("target-b").leads.values())
        from application.business_flows import cockpit_sales
        view = cockpit_sales.customer_sales_view(state(), [{"channel":platform,"external_subject":"77"}], now_ms=1790000000003)
        exact = next(x for x in view if x["lead_id"] == lead.lead_id)
        assert exact["imported_history"] == current.imported_history and exact["next_action"] == "Новый шаг владельца"
        assert exact["confirmed_result"] is None
        assert "История ClientPlatform" in cockpit_sales.screen("sales-lead", (lead.lead_id,), state(), now_ms=1790000000003)[0]
        effects = Effects()
        answer = handle_sales_pipeline({"tenant_id":"t1","business_id":"target-a","user_id":"100","op":"card","arg":lead.lead_id},
                                       effects,ENV,event_store=store)
        assert answer["ok"] and "История ClientPlatform" in effects.sent[0]["text"] and "Позвонить" in effects.sent[0]["text"]
        assert donor.read_bytes()==original
        with sqlite3.connect(donor) as conn:
            conn.execute(f"UPDATE {table} SET status='disabled' WHERE id='r1'")
        snapshot = list(store.iter_events(tenant_id="t1",start_ms=0))
        with pytest.raises(ValueError,match="sales opportunity conflict"):
            tool.run(args,store=store)
        assert list(store.iter_events(tenant_id="t1",start_ms=0))==snapshot


def test_donor_support_import_replays_history_requeues_and_never_grants_access(tmp_path, monkeypatch):
    from uuid import uuid4

    import pytest
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from adapters.api.fastapi.auth_dependencies import AuthDependencyBundle, CompositeAuthPolicy
    from adapters.api.fastapi.business_workspace_support_case_routes import (
        register_business_workspace_support_case_routes,
    )
    from application.business_autonomy.support_case_registry import SupportCaseRegistry
    from application.organization import OrganizationRegistry
    from entrypoints.api.api_key_policy import ApiKeyPolicy, PersistentApiKeyStore
    from entrypoints.api.security_owner_bundle import ApiSecurityOwnerBundle
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
    from scripts.support.issue_case_operator_access import issue_operator_access

    donor = tmp_path / "cp.db"
    _donor(donor)
    ids = {state: str(uuid4()) for state in ("resolved", "claimed", "open", "foreign", "bad")}
    stamp = "2026-01-02T00:00:00+00:00"
    with sqlite3.connect(donor) as conn:
        conn.execute("CREATE TABLE clientplatform_support_cases(id,business_id,category,summary,status,created_by_member_id,claimed_by_operator_user_id,created_at,updated_at,claimed_at,resolved_at)")
        conn.execute("CREATE TABLE clientplatform_support_case_audit_events(id,case_id,business_id,event_type,actor_kind,actor_ref,detail,created_at)")
        conn.execute("CREATE TABLE clientplatform_platform_support_sessions(id,business_id,status)")
        for state, case_id in ids.items():
            src = "OTHER" if state == "foreign" else "B"
            current = state if state in ("claimed", "resolved") else "open"
            op = 42 if current != "open" else None
            conn.execute("INSERT INTO clientplatform_support_cases VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (case_id, src, "technical", state + " support case", current, "m0", op, stamp, stamp,
                 stamp if op else None, stamp if state == "resolved" else None))
            trail = [("created", "tenant_member", "m0", "open")]
            if op:
                trail += [("claimed", "platform_operator", "42", "claimed")]
            if state == "resolved":
                trail += [("resolved", "platform_operator", "42", "resolved")]
            for action, kind, actor, status in trail if state != "bad" else []:
                conn.execute("INSERT INTO clientplatform_support_case_audit_events VALUES(?,?,?,?,?,?,?,?)",
                    (str(uuid4()), case_id, src, action, kind, actor,
                     f'{{"category":"technical","status":"{status}"}}', stamp))
        conn.execute("INSERT INTO clientplatform_platform_support_sessions VALUES(?,?,?)",
                     (str(uuid4()), "B", "active"))
    before = donor.read_bytes()
    for flag in ("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED", "BAI_SALES_BUSINESS_SCOPE_REQUIRED"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    keys = PersistentApiKeyStore(path=tmp_path / "keys.json", pepper="test-pepper")
    policy = ApiKeyPolicy(store=keys)
    claims = InMemoryIdempotencyStore()
    with SqliteEventStore(str(tmp_path / "event.db")) as store:
        reg = OrganizationRegistry(event_store=store, idempotency_store=claims)
        for bid in ("target-a", "target-b"):
            reg.create(tenant_id="t1", business_id=bid, organization_id=bid, idempotency_key=bid, name=bid)
        args = _args(donor, False)
        args.target_business_id = "target-a"
        dry = tool.run(args, store=store)
        assert dry["to_import"]["support_case.created"] == 3
        assert dry["to_import"]["support_case.migration_requeued"] == 1
        assert dry["skipped"]["clientplatform_support_cases:unverified_history"] == 1
        assert "clientplatform_platform_support_sessions" not in dry["donor_rows"]
        cases = SupportCaseRegistry(event_store=store, idempotency_store=claims)
        assert not cases.list(tenant_id="t1", business_id="target-a")
        args.apply = True
        # Interrupt after a canonical historical support fact actually enters the
        # same transaction as the other imported domains. Nothing may survive.
        previous = list(store.iter_events(tenant_id="t1", start_ms=0))
        original_append = store.append_event
        def fail_support(event, **kwargs):
            original_append(event, **kwargs)
            if event.get("source") == "support_case_registry":
                raise RuntimeError("interrupted support import")
        with monkeypatch.context() as patch:
            patch.setattr(store, "append_event", fail_support)
            with pytest.raises(RuntimeError, match="interrupted support import"):
                tool.run(args, store=store)
        assert list(store.iter_events(tenant_id="t1", start_ms=0)) == previous
        assert not cases.list(tenant_id="t1", business_id="target-a")
        assert donor.read_bytes() == before
        assert tool.run(args, store=store)["written"] == dry["facts_total"]
        assert tool.run(args, store=store)["written"] == 0
        args.target_business_id = "target-b"
        with pytest.raises(ValueError, match="conflict"):
            tool.run(args, store=store)
        assert not cases.list(tenant_id="t1", business_id="target-b")
        assert donor.read_bytes() == before
        # Same real authenticated owner/operator endpoints as native records.
        _, owner_key = policy.issue_owner_session(tenant_id="t1", business_id="target-a", subject="owner")
        _, wrong_key = policy.issue_owner_session(tenant_id="t1", business_id="target-b", subject="wrong")
        _, op_key = issue_operator_access(store=keys, tenant_id="t1", business_id="target-a", operator_id="operator")
        auth = AuthDependencyBundle(auth_policy=CompositeAuthPolicy(api_key_policy=policy),
             security_guard=ApiSecurityOwnerBundle.default(audit_path=tmp_path / "audit.jsonl").api_surface_guard)
        router = APIRouter()
        register_business_workspace_support_case_routes(router=router, auth_bundle=auth, support_cases=cases)
        app = FastAPI()
        app.include_router(router)
        owner, other, operator = ({"X-API-Key": k} for k in (owner_key, wrong_key, op_key))
        with TestClient(app, base_url="https://testserver") as client:
            owner_path, op_path = "/business-workspace/support-cases", "/platform-support/cases"
            assert {r["id"]: r["status"] for r in client.get(owner_path, headers=owner).json()["cases"]} == {
                ids["resolved"]: "resolved", ids["claimed"]: "open", ids["open"]: "open"}
            assert client.get(owner_path, headers=other).json()["cases"] == []
            queue = client.get(op_path, headers=operator).json()["cases"]
            assert {r["id"] for r in queue} == {ids["open"], ids["claimed"]}
            trail = client.get(owner_path + "/" + ids["claimed"] + "/history", headers=owner).json()
            assert [r["action"] for r in trail["entries"]] == ["created", "claimed", "migration_requeued"]
            assert [r["source"] for r in trail["entries"]] == ["clientplatform", "clientplatform", "migration"]
            access = client.get(owner_path + "/" + ids["claimed"] + "/access", headers=owner).json()
            assert access["reason"] == "not_granted" and access["total"] == 0
            claim = client.post(op_path + "/" + ids["claimed"] + "/claim", headers=operator,
                               json={"expected_revision": 3, "idempotency_key": "claim-import"})
            assert claim.status_code == 200 and claim.json()["claimed_by_operator_user_id"] == "operator"
            assert client.post(op_path + "/" + ids["claimed"] + "/diagnostics", headers=operator,
                               json={"idempotency_key": "no-imported-grant"}).status_code == 409
        args.target_business_id = "target-a"
        assert tool.run(args, store=store)["written"] == 0  # native lifecycle is not overwritten
        with sqlite3.connect(donor) as conn:
            conn.execute("UPDATE clientplatform_support_cases SET summary='changed after import' WHERE id=?",
                         (ids["resolved"],))
        with pytest.raises(ValueError, match="support_case_donor_import_conflict"):
            tool.run(args, store=store)
        assert cases.get(tenant_id="t1", business_id="target-a", case_id=ids["resolved"])["summary"] == "resolved support case"
