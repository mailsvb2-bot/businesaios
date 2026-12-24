"""ClientPlatform people, permissions, events and programs: refusals survive, nothing is granted or started by an import."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from application.business_flows import event_channels, event_consent, event_series, ladder, promotions
from application.business_flows import public_events as pe
from application.business_flows import sales as sl
from application.business_flows.projection import flow_payloads
from application.commerce.phase18_program_publication_registry import ProgramPublicationRegistry
from application.organization import OrganizationRegistry
from application.public_site.event_landing_registry import EventLandingRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.platform.donor_db_reader import read_donor
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore
from scripts.migration import donor_import as tool

T, LATER = "2026-01-01T10:00:00+00:00", "2026-02-01T10:00:00+00:00"
SLUG, HASHES = "s" * 32, [hashlib.sha256(f"p{i}@x.ru".encode()).hexdigest() for i in range(3)]
PAGE = json.dumps({"eyebrow": "Онлайн", "hero_title": "Живая", "hero_subtitle": "", "audience_title": "Кому", "audience_points": ["Всем"], "outcomes_title": "Что",
                   "outcome_points": ["Опыт"], "agenda_title": "План", "agenda_points": [], "speaker_title": "Кто", "speaker_text": "", "faq_title": "FAQ",
                   "faq": [], "cta_title": "Запись", "cta_text": "", "theme": "calm"}, ensure_ascii=False)


def _registration(i, status="registered", customer=None):
    return dict(id=f"r{i}", event_id="e1", customer_id=customer, status=status, name=f"Гость {i}", email=f"p{i}@x.ru", phone=None, identity_hash=HASHES[i],
                source="vk", campaign_ref="c1", token=f"token-{i}" * 5, consent_version="v2", consented_at=T, registered_at=T)


def _consent(cid, i, action, channels, at):
    return dict(id=cid, event_id="e1", registration_id=f"r{i}", action=action, advertiser_label="Студия", consent_text_version="v1" if action == "grant" else None,
                consent_text_sha256=event_consent.text_sha256("Студия") if action == "grant" else None, channels_csv=channels, occurred_at=at)


def donor_tables():
    return {
        "businesses_unread_secret": [dict(token="secret")],
        "customers": [dict(id="c1", display_name="Анна", status="active", created_at=T)],
        "customer_identities": [dict(id="i1", customer_id="c1", platform="telegram", external_subject="555", display_name=None, status="active")],
        "clientplatform_sales_contact_suppressions": [dict(customer_id="c1", platform="telegram", reason="do_not_contact", created_at=T),
                                                      dict(customer_id="c9", platform="vk", reason="opt_out", created_at=T)],
        "clientplatform_events": [dict(id="e1", kind="webinar", status="published", title="Вебинар", starts_at="2099-01-01T09:00:00+00:00", ends_at=None,
                                       timezone_name="Europe/Moscow", provider_key="zoom", join_url="https://zoom.us/j/1", offer_url=None, public_slug=SLUG,
                                       consent_version="v2", created_at=T, updated_at=T)],
        "clientplatform_event_sessions": [dict(id=f"x{n}", event_id="e1", position=n, starts_at=f"2099-01-0{n}T09:00:00+00:00", ends_at=None, provider_key="zoom",
                                               join_url=f"https://zoom.us/j/{n}", created_at=T) for n in (1, 2)],
        "clientplatform_event_registrations": [_registration(0, customer="c1"), _registration(1), _registration(2, status="cancelled")],
        "clientplatform_event_registration_channels": [dict(event_id="e1", registration_id="r0", platform="telegram", external_subject="555", verified_at=T)],
        "clientplatform_event_commercial_consent_events": [_consent("g0", 0, "grant", "email,telegram", T), _consent("g1", 1, "grant", "email", T),
                                                           _consent("w1", 1, "revoke", "email", LATER), _consent("g2", 2, "grant", "email", T)],
        "clientplatform_event_commercial_channel_state": [dict(event_id="e1", registration_id=r, platform=p, status=s) for r, p, s in
            (("r0", "email", "active"), ("r0", "telegram", "active"), ("r1", "email", "revoked"), ("r2", "email", "active"))],
        "clientplatform_event_followup_settings": [dict(enabled=0, segment_no_show=0, segment_attended=1, segment_join_signal=1, segment_offer_clicked=1, created_at=T)],
        "clientplatform_event_content_preferences": [dict(event_id="e1", stage="warmup", mode="text", created_at=T)],
        "clientplatform_event_landing_profiles": [dict(event_id="e1", draft_json=PAGE.replace("Живая", "Черновик"), published_json=PAGE, created_at=T, preview_token_digest="d")],
        "business_offerings": [dict(id="o1", title="Йога", status="active")],
        "booking_slots": [dict(id="s1", offering_id="o1", starts_at="2099-02-01T12:00:00+00:00", duration_minutes=60, status="open", booked_customer_id=None, created_at=T)],
        "promotion_campaigns": [dict(id="p1", booking_slot_id="s1", channel="vk", source_token="Old_token_123456", creative_id="cr", headline="Йога", primary_text="Текст",
                                     description="Д", cta="Записаться", creative_style="trust", status="active", created_at=T)],
        "commercial_ladders": [dict(id="l1", name="Л", status="active", created_at=T)],
        "commercial_ladder_steps": [dict(id="ls1", ladder_id="l1", position=0, kind="audit", title="Аудит", min_evidence_score=0.4, requires_human_approval=1, created_at=T)],
        "programs": [dict(id="pr1", title="Курс", status="active", created_at=T), dict(id="pr2", title="Черновик", status="draft", created_at=T)],
        "lessons": [dict(id=f"le{n}", program_id="pr1", position=n, title=f"Урок {n}", content_kind="text", content_ref=f"Текст {n}", status="active") for n in (1, 2)],
        "enrollments": [dict(id="en1", program_id="pr1", customer_id="c1", status="active")],
        "lesson_progress": [dict(id="lp1", program_id="pr1", enrollment_id="en1", lesson_id="le1", status="completed")],
    }


def write_donor(path, tables):
    with sqlite3.connect(path) as conn:
        for table, rows in tables.items():
            columns = ["business_id", *rows[0]]
            conn.execute(f"CREATE TABLE {table} ({','.join(columns)})")
            conn.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(columns))})", [("B", *row.values()) for row in rows])


@pytest.fixture
def target(tmp_path, monkeypatch):
    for key, value in {"BAI_BUSINESS_ROLE_BINDINGS_ENABLED": "1", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED": "1", "BAI_SALES_BUSINESS_SCOPE_REQUIRED": "1", "ADMIN_USER_IDS": "100",
                       "BUSINESAIOS_SECRET_VAULT_BACKEND": "memory", "APP_API_IDEMPOTENCY_PATH": str(tmp_path / "claims.db")}.items():
        monkeypatch.setenv(key, value)
    from security.secret_vault import InMemorySecretVault

    vault = InMemorySecretVault()
    monkeypatch.setattr(tool, "build_default_secret_vault", lambda: vault)
    with SqliteEventStore(str(tmp_path / "events.db")) as store:
        OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id="t1", business_id="shop", organization_id="shop", name="Студия", idempotency_key="o")
        yield store, tmp_path / "cp.db"


def run(store, path, **change):
    return tool.run(argparse.Namespace(**{"donor": str(path), "business_id": "B", "target_business_id": "shop", "tenant": "t1", "owner_user_id": "100",
                                          "apply": True, "with_customers": True, **change}), store=store)


def test_everything_arrives_once_and_refusals_stay_refusals(target):
    store, path = target
    write_donor(path, donor_tables())
    before = len(list(store.iter_events(tenant_id="t1", start_ms=0)))
    dry = run(store, path, apply=False)
    assert dry["mode"] == "dry-run" and len(list(store.iter_events(tenant_id="t1", start_ms=0))) == before
    report = run(store, path)
    count = len(list(store.iter_events(tenant_id="t1", start_ms=0)))
    again = run(store, path)
    assert again["written"] == 0 and len(list(store.iter_events(tenant_id="t1", start_ms=0))) == count

    def facts(kind):
        return flow_payloads(store, tenant_id="t1", event_type=kind, business_id="shop")

    events = facts("event_series@v1")
    board = pe.replay(events)
    event = pe.by_slug(board, SLUG)
    assert event.title == "Вебинар" and event.business_id == "shop" and len(board.sessions[event.event_id]) == 2
    guest = {r.email_hash: r for r in board.registrations.values()}
    assert [guest[h].status for h in HASHES] == ["registered", "registered", "cancelled"] and guest[HASHES[0]].customer_id
    assert [event_consent.active_channels(events, guest[h].registration_id) for h in HASHES] == [("email", "telegram"), (), ()]
    assert list(event_channels.channels(events).values()) == ["555"]
    # the old personal link still works, and the same person cannot register twice
    assert pe.cancel_registration_by_token(board, "token-0" * 5)[0]["registration_id"] == guest[HASHES[0]].registration_id
    assert pe.register(board, slug=SLUG, name="X", email="p0@x.ru", consent=True, now=datetime(2026, 5, 1, tzinfo=UTC)) == (None, None)
    state = event_series.replay(events)
    assert state.followups_on is False and state.segments_off == {"no_show"} and state.content_modes == {(event.event_id, "warmup"): "text"}
    assert promotions.by_token(promotions.replay(facts("bookings@v1")), "Old_token_123456").channel == "vk"
    assert [s.title for s in ladder.replay(facts("offer_ladder@v1"))[0]] == ["Аудит"]
    assert report["skipped"]["clientplatform_sales_contact_suppressions:no_known_address"] == 1

    page = EventLandingRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).get(tenant_id="t1", business_id="shop", event_id=event.event_id)
    assert page.public_content().hero_title == "Живая" and page.preview().hero_title == "Черновик"
    courses = ProgramPublicationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
    course = courses.list_for_business(tenant_id="t1", business_id="shop")[0]
    assert course["title"] == "Курс" and len(course["lessons"]) == 2
    assert [e["customer_id"] for e in courses.list_enrollments(tenant_id="t1", business_id="shop", program_id=course["id"])] == [guest[HASHES[0]].customer_id]
    assert report["owned_records"]["lesson_progress:kept_in_clientplatform_only"] == 1
    assert "p0@x.ru" not in repr(list(store.iter_events(tenant_id="t1", start_ms=0))) and "token-0token-0" not in repr(events)


def test_a_person_who_refused_is_not_contacted_when_they_write_later(target):
    store, path = target
    write_donor(path, donor_tables())
    run(store, path)
    refusals = flow_payloads(store, tenant_id="t1", event_type="sales_pipeline@v1", business_id="shop")
    inbound = {"step": "lead_inbound", "lead_id": "lead_new", "name": "Анна", "source": "telegram", "customer_id": "555", "business_id": "shop", "dedupe_key": "k"}
    lead = sl.replay([*refusals, inbound]).leads["lead_new"]
    assert lead.followup_suppressed
    assert not sl.replay([*refusals, {**inbound, "customer_id": "556"}]).leads["lead_new"].followup_suppressed
    assert not sl.replay([*refusals, {**inbound, "business_id": "other"}]).leads["lead_new"].followup_suppressed


def test_inconsistent_consent_stops_the_whole_import(target):
    store, path = target
    tables = donor_tables()
    tables["clientplatform_event_commercial_channel_state"][0]["status"] = "revoked"
    write_donor(path, tables)
    before = len(list(store.iter_events(tenant_id="t1", start_ms=0)))
    with pytest.raises(ValueError, match="consent history"):
        run(store, path)
    assert len(list(store.iter_events(tenant_id="t1", start_ms=0))) == before


def test_new_refusal_is_added_by_a_repeated_import(target):
    store, path = target
    tables = donor_tables()
    write_donor(path, tables)
    run(store, path)
    path.unlink()
    tables["clientplatform_event_commercial_consent_events"].append(_consent("w0", 0, "revoke", "email,telegram", LATER))
    for row in tables["clientplatform_event_commercial_channel_state"]:
        row["status"] = "revoked"
    write_donor(path, tables)
    assert run(store, path)["written"] == 1
    events = flow_payloads(store, tenant_id="t1", event_type="event_series@v1", business_id="shop")
    assert not any(event_consent.active_channels(events, rid) for rid in pe.replay(events).registrations)


def test_postgres_address_comes_only_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CP_DSN", "mysql://x")
    with pytest.raises(ValueError, match="PostgreSQL address"):
        read_donor("env:CP_DSN", "B")
    write_donor(tmp_path / "cp.db", donor_tables())
    rows = read_donor(str(tmp_path / "cp.db"), "B")
    assert "businesses_unread_secret" not in rows and "preview_token_digest" not in rows["clientplatform_event_landing_profiles"][0]
