"""Owner picker on real isolated event stores; only the messenger transport is injected."""
from __future__ import annotations

import os
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from application.business_flows import bookings, catalog, owner_booking_journey
from application.business_flows.projection import flow_rows
from application.organization.registry import OrganizationRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_business_ops_summary
from runtime.messaging import CHANNEL_SPECS
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

NOW = 1_800_000_000_000


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_owner_booking_catalog_selection_and_confirmed_slot(backend, tmp_path, monkeypatch):
    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    monkeypatch.setenv("ADMIN_USER_IDS", "")
    if backend == "postgres":
        from runtime.platform.event_store.postgres_event_store import PostgresEventStore
        from runtime.platform.postgres_migration_runner import apply_postgres_migrations

        dsn = os.getenv("BAI_TEST_STAGE49_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage49 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage49", "/bai_stage49_proof")
        apply_postgres_migrations(dsn)
        factory = PostgresEventStore(dsn, enabled=True)
    else:
        factory = SqliteEventStore(str(tmp_path / "booking-catalog.sqlite"))
    tenant, actor = "booking-catalog-" + uuid4().hex, "owner-catalog"
    sent, lost = [], False
    with factory as store:
        org = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
        for bid in ("own", "other"):
            org.create(tenant_id=tenant, business_id=bid, organization_id=bid, name=bid, idempotency_key=bid)
            store.append_event({"tenant_id": tenant, "event_type": "admin_role_set", "user_id": "root",
                                "payload": {"business_id": bid, "target_user_id": actor, "role": "owner", "enabled": True}})
        def facts(bid, kind):
            return [p for _, p in flow_rows(store, tenant_id=tenant, business_id=bid, event_type=kind, strict=True)]
        def append(bid, fact, kind="business_admin@v1"):
            store.append_event({"tenant_id": tenant, "event_type": kind, "user_id": actor,
                                "payload": {**fact, "business_id": bid, "tenant_id": tenant}})
        def add(bid, title):
            fact = catalog.create_offering(catalog.replay(facts(bid, "business_admin@v1")), f"individual | {title}")
            append(bid, fact)
            return fact["offering_id"]
        for index in range(10):
            offered = add("own", f"Сервис {index:02d}" if index < 9 else "Я сервис  09")
        add("other", "Я сервис  09")
        def track(**kw):
            append(kw["payload"]["business_id"], kw["payload"], kw["event_type"])
            return {"ok": not lost}
        def send(**kw):
            sent.append(kw)
            if kw.get("track_event_type"):
                track(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=kw["user_id"])
            return {"ok": True, "router_evidence": {"source": kw.get("channel", "telegram"), "message_id": len(sent)}}
        effects = SimpleNamespace(send_message=send, track_event=track)
        def screen(callback, channel="telegram", bid="own", *, op="cockpit", handler=handle_business_ops_summary):
            env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
            result = handler({"tenant_id": tenant, "business_id": bid, "user_id": actor,
                "channel": channel, "provider_account_id": "isolated-" + channel, "conversation_ref": actor,
                "op": op, "arg": callback}, effects, env, event_store=store, now_ms=NOW)
            msg = sent[-1]
            return result, msg["text"], [b for row in (msg.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        def callbacks(buttons):
            return [b["callback_data"] for b in buttons]
        def selected(channel):
            _, text, buttons = screen("cpm:bk-open", channel)
            assert "Страница 1/2" in text and "cpm:bk-open:1" in callbacks(buttons)
            _, text, buttons = screen("cpm:bk-open:1", channel)
            assert "Страница 2/2" in text and offered in text
            return next(b["callback_data"] for b in buttons if "Я сервис  09" in b["text"])
        old = selected("telegram")
        add("own", "А первый")  # changing the page index must not change an issued stable selection
        assert old == selected("telegram")
        assert "неактуальна" in screen(old, bid="other")[1]
        ref = old.rsplit(":", 1)[1]
        assert "неактуальна" in screen("cpm:bk-months:9")[1]
        channels = tuple(k for k in CHANNEL_SPECS if k != "api")
        assert len(channels) == 15
        for index, channel in enumerate(channels):
            callback = selected(channel)
            _, text, buttons = screen(callback, channel)
            assert "Я сервис  09" in text
            assert f"cpm:bk-dates:{ref}:202701" in callbacks(buttons)
            _, _, buttons = screen(f"cpm:bk-dates:{ref}:202701", channel)
            assert f"cpm:bk-times:{ref}:20270120" in callbacks(buttons)
            hours, mins = divmod(index, 2)
            stamp = f"20270120{8+hours:02d}{30*mins:02d}"
            _, _, buttons = screen(f"cpm:bk-dur:{ref}:{stamp}", channel)
            create = f"cpm:bk-new:{ref}-{stamp}:60"
            assert create in callbacks(buttons) and len(create.encode()) <= 64
            result, text, _ = screen(create, channel)
            assert result["ok"] and "Свободное время добавлено" in text
            # Canonical Web owner view of the same ledger, not a second booking store.
            rows = facts("own", "bookings@v1")
            views = [owner_booking_journey.booking_slot_view(slot, rows) for slot in bookings.replay(rows).values()]
            assert len(views) == index + 1 and all(v["offering_id"] == offered and v["title"] == "Я сервис  09" for v in views)
            assert all(p["user_id"] == actor for p in rows)
            assert "уже добавлено" in screen(create, channel)[1]
        assert not facts("other", "bookings@v1")
        lost = True
        create = f"cpm:bk-new:{ref}-202701211030:60"
        result, text, _ = screen(create)
        assert not result["ok"] and "не подтверждена" in text
        lost = False
        assert "уже добавлено" in screen(create)[1]
        assert len(facts("own", "bookings@v1")) == 16
        append("own", catalog.rename_offering(catalog.replay(facts("own", "business_admin@v1")), f"{offered} | Новое имя"))
        assert "неактуальна" in screen(old)[1]
        assert "Не получилось" in screen(f"cpm:bk-new:{ref}-202701221030:60")[1]
        assert len(facts("own", "bookings@v1")) == 16
        # Same title/time is not identity: different product formats must remain selectable.
        first = catalog.create_offering(catalog.replay(facts("own", "business_admin@v1")), "individual | Same service")
        append("own", first)
        second = catalog.create_offering(catalog.replay(facts("own", "business_admin@v1")), "group | Same service")
        append("own", second)
        old_slot = bookings.parse_slot("2027-01-23 10:30 60 Same service", now_ms=NOW)
        append("own", {**old_slot, "offering_id": first["offering_id"], "user_id": actor}, "bookings@v1")
        # Existing title-derived IDs remain stable, including old recorded bookings.
        for item, expected_text in ((first, "уже добавлено"), (second, "Свободное время добавлено")):
            ref = bookings.stable_id("bo", (tenant, "own", "Europe/Moscow", item["offering_id"], "Same service"))
            action = f"cpm:bk-new:{ref}-202701231030:60"
            assert expected_text in screen(action)[1]
            assert "уже добавлено" in screen(action)[1]
        rows = facts("own", "bookings@v1")
        views = [owner_booking_journey.booking_slot_view(slot, rows) for slot in bookings.replay(rows).values() if slot.title == "Same service"]
        assert len(views) == 2 and {v["offering_id"] for v in views} == {first["offering_id"], second["offering_id"]}
        assert next(v["id"] for v in views if v["offering_id"] == first["offering_id"]) == old_slot["slot_id"]
        # Owner controls show distinguishable selections, including exact identity.
        _, _, buttons = screen("cpm:bk-open")
        same = [b for b in buttons if "Same service" in b["text"]]
        assert len(same) == 2 and len({b["text"] for b in same}) == 2
        for item in (first, second):
            assert any(item["offering_id"] in b["text"] for b in same)
        # Text owner route and cockpit share the same identity and don't append on retry.
        for item in (first, second):
            command = f"2027-01-24 10:30 60 #{item['offering_id']}"
            assert "Слот открыт" in screen(command, op="add_slot", handler=handle_bookings)[1]
            count = len(facts("own", "bookings@v1"))
            assert "уже добавлено" in screen(command, op="add_slot", handler=handle_bookings)[1]
            ref = bookings.stable_id("bo", (tenant, "own", "Europe/Moscow", item["offering_id"], "Same service"))
            assert "уже добавлено" in screen(f"cpm:bk-new:{ref}-202701241030:60")[1]
            assert len(facts("own", "bookings@v1")) == count
        append("own", catalog.rename_offering(catalog.replay(facts("own", "business_admin@v1")), f"{first['offering_id']} | Same renamed"))
        count = len(facts("own", "bookings@v1"))
        renamed = bookings.stable_id("bo", (tenant, "own", "Europe/Moscow", first["offering_id"], "Same renamed"))
        assert "уже добавлено" in screen(f"cpm:bk-new:{renamed}-202701231030:60")[1]
        assert len(facts("own", "bookings@v1")) == count
        # A conflicting historical record is not silently selected or overwritten.
        append("own", {**old_slot, "slot_id": "slot_historical_duplicate", "offering_id": first["offering_id"], "user_id": actor}, "bookings@v1")
        count += 1
        assert "несколько исторических записей" in screen(f"cpm:bk-new:{renamed}-202701231030:60")[1]
        assert len(facts("own", "bookings@v1")) == count
