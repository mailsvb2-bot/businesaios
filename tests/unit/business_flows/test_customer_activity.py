"""Customer counters on the owner's KPI screen come from the one customer registry; staff are not customers."""
from __future__ import annotations

from datetime import UTC, datetime

from crm.customer_registry import CustomerRegistry
from reliability.idempotency_store import InMemoryIdempotencyStore
from runtime.handler_impl.domains.admin_ops import render_admin_analytics
from security.secret_vault import InMemorySecretVault

DAY = 86_400_000
NOW = int(datetime(2026, 10, 23, 22, 30, tzinfo=UTC).timestamp() * 1000)  # already 24 October in Moscow


def test_kpi_counts_customers_by_owner_day_without_staff_archived_or_other_businesses(flow, monkeypatch):
    monkeypatch.setenv("ADMIN_USER_IDS", "99")
    monkeypatch.setattr(flow.store, "append_event", flow.store.events.append, raising=False)
    registry = CustomerRegistry(event_store=flow.store, idempotency_store=InMemoryIdempotencyStore(), pii_vault=InMemorySecretVault())

    def person(subject, at, *, channel="telegram", business="b1"):
        return registry.ensure_customer_identity(tenant_id="t1", business_id=business, channel=channel, external_subject=subject, occurred_at_ms=at).customer.customer_id

    old = person("1", NOW - 20 * DAY)
    registry.record_contact(tenant_id="t1", business_id="b1", customer_id=old, channel="telegram", external_subject="1", contact_id="m1", occurred_at_ms=NOW - 60_000)
    person("v2", NOW - 2 * 3_600_000, channel="vk")  # 23 October in Moscow: not "today"
    person("99", NOW - 1000)  # the owner
    person("5", NOW - 1000, business="b2")
    gone = person("6", NOW - 1000)
    registry.archive_customer(tenant_id="t1", business_id="b1", customer_id=gone, occurred_at_ms=NOW - 500)
    got = CustomerRegistry.activity(flow.store, tenant_id="t1", business_id="b1", staff_telegram_ids=["99"], now_ms=NOW)
    assert got == {"total": 2, "new_today": 0, "new_7d": 1, "active_today": 1, "by_channel": {"telegram": 1, "vk": 1}}
    text = render_admin_analytics(event_store=flow.store, tenant_id="t1", route="admin:kpi", business_id="b1", now_ms=NOW)
    assert "Клиентов: 2, новых сегодня 0, за 7 дней 1, писали сегодня 1" in text and "vk: 1" in text
