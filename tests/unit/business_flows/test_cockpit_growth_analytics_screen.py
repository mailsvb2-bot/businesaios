from __future__ import annotations

import pytest

from application.business_flows import bookings as bk
from application.business_flows import cockpit as cp
from application.business_flows import cockpit_growth_analytics as ga

NOW = 1_800_000_000_000
DAY = 86_400_000


def _snap() -> cp.Snapshot:
    slots = [
        bk.Slot("a", "Йога", NOW - DAY, 60, status="booked", customer_id="u1"),
        bk.Slot("b", "Йога", NOW - 20 * DAY, 60, status="booked", customer_id="u2"),
    ]
    return cp.Snapshot(all_slots=slots, now_ms=NOW)


def test_growth_analytics_screen_period_and_honest_limits() -> None:
    text, rows = cp.render(cp.parse("cpm:growth-an:7"), _snap(), is_owner=True)
    assert "7 дн." in text and "Записи: 1" in text and "Подтверждённая выручка: нет данных" in text
    assert "источники выручки не отслеживаются" in text
    assert "cpm:growth-an:30" in [cb for r in rows for _, cb in r]
    assert "Записи: 2" in cp.render(cp.parse("cpm:growth-an:30"), _snap(), is_owner=True)[0]
    assert "cpm:growth-an:7" in [
        cb for r in cp.render(cp.parse("cpm:growth"), _snap(), is_owner=True)[1] for _, cb in r
    ]


def test_restricted_role_hides_business_results() -> None:
    text = ga.screen(_snap(), role="marketer")
    assert "Записи" not in text and "недоступны для роли" in text


def test_local_calendar_period_does_not_promote_manual_money_or_late_replies() -> None:
    from datetime import UTC, datetime

    def ms(timestamp):
        return int(datetime.fromisoformat(timestamp).astimezone(UTC).timestamp() * 1000)

    # Seven local calendar dates across the spring DST transition, not 168h.
    start = ms("2027-03-26T00:00:00+01:00")
    now = ms("2027-04-01T10:00:00+02:00")
    def pay(payment_id, amount, currency, business="one"):
        return dict(step="payment_recorded", payment_id=payment_id, amount_minor=amount,
                    currency=currency, business_id=business, tenant_id="t")
    old = pay("old", 10000, "RUB")
    refund = dict(step="payment_refunded", payment_id="old", refund_id="r", amount_minor=4000,
                  business_id="one", tenant_id="t")
    rows = [(start-1, old), (start, refund), (start+1, refund),
            (start+2, pay("new", 2500, "USD")), (now, pay("now", 1000, "RUB")),
            (now+1, pay("future", 999900, "RUB")), (now, pay("foreign", 888800, "RUB", "two"))]
    sales = [(start-1, dict(step="lead_added", lead_id="old", name="old")),
             (start, dict(step="lead_inbound", lead_id="old")),
             (start, dict(step="lead_added", lead_id="new", name="new")),
             (now, dict(step="lead_inbound", lead_id="new")),
             (now+1, dict(step="lead_added", lead_id="future"))]
    snap = cp.Snapshot(now_ms=now, timezone_name="Europe/Berlin", tenant_id="t", business_id="one",
                       admin_rows=rows, sales_rows=sales)
    report = ga.snapshot_from_cockpit(snap, period_days=7)
    assert (str(report.period_from), str(report.period_to)) == ("2027-03-26", "2027-04-01")
    assert report.journey.leads == 1
    assert report.journey.paid_customers is None and not report.journey.verified_revenue_by_currency
    assert [(r.currency, r.amount_minor) for r in report.owner_recorded_money] == [("RUB", -3000), ("USD", 2500)]
    text = ga.screen(snap, period_days=7)
    assert "Подтверждённая выручка: нет данных" in text and "-30.00 RUB" in text and "25.00 USD" in text
    assert "9999" not in text and "8888" not in text
    assert ga.snapshot_from_cockpit(snap, period_days=30).journey.leads == 2
    assert "RUB" not in ga.screen(snap, role="marketer")


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_native_growth_period_uses_durable_owner_records(tmp_path, monkeypatch, backend):
    import os
    from types import SimpleNamespace
    from urllib.parse import urlparse
    from uuid import uuid4

    from application.organization.registry import OrganizationRegistry
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime.handler_impl.domains.business_flow_ops import handle_business_ops_summary
    from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

    monkeypatch.setenv("BAI_BUSINESS_ROLE_BINDINGS_ENABLED", "1")
    observed = 1_760_000_000_000  # past durable facts, not future events filtered by EventStore
    tenant, actor = "tenant-growth-" + uuid4().hex, "owner-growth"
    sent = []
    def send(**kwargs):
        sent.append(kwargs)
        return {"ok": True, "router_evidence": {"source": "telegram", "message_id": len(sent)}}
    if backend == "postgres":
        from runtime.platform.event_store.postgres_event_store import PostgresEventStore

        dsn = os.getenv("BAI_TEST_STAGE44_POSTGRES_DSN")
        if not dsn:
            pytest.skip("isolated stage44 PostgreSQL DSN not supplied")
        parsed = urlparse(dsn)
        assert (parsed.hostname, parsed.username, parsed.path) == ("127.0.0.1", "bai_stage44", "/bai_stage44_proof")
        factory = PostgresEventStore(dsn, enabled=True)
    else:
        factory = SqliteEventStore(str(tmp_path / "growth.sqlite"))
    with factory as store:
        org = OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore())
        for business in ("one", "two"):
            org.create(tenant_id=tenant, business_id=business, organization_id=business, name=business, idempotency_key=business)
            store.append_event({"tenant_id": tenant, "event_type": "admin_role_set", "user_id": "root",
                "payload": {"business_id": business, "target_user_id": actor, "role": "owner", "enabled": True}})
        def add(business, at, event_type, payload):
            store.append_event({"tenant_id": tenant, "event_type": event_type, "user_id": actor,
                "timestamp_ms": at, "payload": {"business_id": business, "tenant_id": tenant, **payload}})
        for business, amount in (("one", 2500), ("two", 7300)):
            add(business, observed-20*DAY, "business_admin@v1",
                dict(step="payment_recorded", payment_id="old", amount_minor=10000, currency="RUB", offering="Service", reference="old"))
            add(business, observed-DAY, "business_admin@v1",
                dict(step="payment_refunded", payment_id="old", refund_id="refund", amount_minor=1000))
            add(business, observed-DAY, "business_admin@v1",
                dict(step="payment_recorded", payment_id="new", amount_minor=amount, currency="USD", offering="Service", reference="new"))
            add(business, observed-DAY, "sales_pipeline@v1", dict(step="lead_added", lead_id="lead", name="New"))
        def screen(business, arg):
            env = SimpleNamespace(decision=SimpleNamespace(decision_id=uuid4().hex, correlation_id=uuid4().hex))
            result = handle_business_ops_summary({"tenant_id": tenant, "business_id": business, "user_id": actor,
                "op": "cockpit", "arg": arg}, SimpleNamespace(send_message=send), env, event_store=store, now_ms=observed)
            assert result["ok"]
            msg = sent[-1]
            return msg["text"], [b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
        first, buttons = screen("one", "cpm:growth-an:7")
        assert "Обращения: 1" in first and "-10.00 RUB" in first and "25.00 USD" in first
        assert "73.00 USD" not in first and "Подтверждённая выручка: нет данных" in first
        assert "cpm:growth-an:30" in buttons
        long, _ = screen("one", "cpm:growth-an:30")
        assert "90.00 RUB" in long and "25.00 USD" in long
        other, _ = screen("two", "cpm:growth-an:7")
        assert "73.00 USD" in other and "25.00 USD" not in other
