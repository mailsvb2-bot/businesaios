"""Scheduled business work: loop -> DecisionCore policy -> real handlers. The full-boot case runs in an isolated process."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from application.business_flows import (
    event_consent,  # binds the real active_businesses before the fixture replaces it
)
from application.business_flows.projection import flow_payloads
from contracts.action_budget import AUTOMATION_POLICY_ID
from core.policies.offer_outcome_emit_policy import AUTOMATION_JOBS, BusinessAutomationPolicyV1
from runtime.handler_impl.domains.business_flow_ops import (
    handle_bookings,
    handle_business_admin,
    handle_event_series,
    handle_sales_pipeline,
)
from runtime.integration import business_automation_loop as loop

NOW = 1_800_000_000_000  # 2027-01-15 11:00 Moscow
HOUR = 3_600_000
ENV = {"BAI_BUSINESS_AUTOMATION_ENABLED": "1", "BAI_BOOKINGS_BUSINESS_SCOPE_REQUIRED": "1", "BAI_SALES_BUSINESS_SCOPE_REQUIRED": "1",
       "ADMIN_USER_IDS": "100"}


class Store:
    def __init__(self):
        self.events, self.settings = [], {}

    def get_setting(self, *, tenant_id, key):
        return self.settings.get(key)

    def compare_and_set_setting(self, *, tenant_id, key, expected, value):
        if self.settings.get(key) != expected:
            return False
        self.settings[key] = dict(value)
        return True

    def add(self, kind, payload, business="b"):
        self.events.append({"tenant_id": "t", "user_id": "100", "event_type": kind, "timestamp_ms": NOW - 9 * HOUR + len(self.events),
                            "event_id": str(len(self.events)), "payload": {"tenant_id": "t", "business_id": business, **payload}})

    def iter_events(self, *, tenant_id, start_ms=0, end_ms=None, user_id=None, event_type=None, **_):
        return [e for e in self.events if e["tenant_id"] == tenant_id and event_type in (None, e["event_type"]) and user_id in (None, e["user_id"])]


class Effects:
    def __init__(self, store):
        self.store, self.sent, self.fail = store, [], False

    def track_event(self, *, event_type, payload, **_):
        self.store.add(event_type, payload, payload.get("business_id", ""))
        return {"ok": True}

    def send_message(self, **kw):
        self.sent.append((kw["user_id"], kw["text"]))
        if self.fail:
            return {"ok": False}
        if kw.get("track_event_type"):
            self.store.add(kw["track_event_type"], kw["track_payload"], kw["track_payload"].get("business_id", ""))
        return {"ok": True, "router_evidence": {"source": "telegram", "message_id": 1}}


@pytest.fixture
def world(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    store = Store()
    fx = Effects(store)
    active = lambda _store, *, tenant_id: {"b": "Студия"}  # noqa: E731
    monkeypatch.setattr(loop, "active_businesses", active)
    monkeypatch.setattr("application.organization.registry.active_businesses", active)
    monkeypatch.setattr("runtime.handler_impl.domains.business_flow_ops.active_businesses", active)
    clock = {"now": NOW}
    handlers = {"bookings@v1": handle_bookings, "event_series@v1": handle_event_series, "sales_pipeline@v1": handle_sales_pipeline,
                "business_admin@v1": handle_business_admin}
    decided = []

    def run(state):
        action = BusinessAutomationPolicyV1().propose(state)
        decided.append((action.action, action.payload["op"], action.payload.get("business_id", "")))
        env = SimpleNamespace(decision=SimpleNamespace(decision_id=f"d{len(decided)}", correlation_id="c", policy_id=AUTOMATION_POLICY_ID))
        out = handlers[action.action](action.payload, fx, env, event_store=store, now_ms=clock["now"])
        return SimpleNamespace(ok=out.get("ok"), error=out.get("reason"))

    automation = loop.BusinessAutomationLoop(tenant_id="t", event_store=store, run=run)

    def tick(minutes=0):
        clock["now"] += minutes * 60_000
        automation._next = 0.0
        return automation.tick(now_ms=clock["now"])

    return SimpleNamespace(store=store, fx=fx, tick=tick, decided=decided, loop=automation, clock=clock)


def book(world, *, hours, business="b", slot="s1", customer="555"):
    at = NOW + int(hours * HOUR)
    world.store.add("bookings@v1", {"step": "slot_opened", "slot_id": slot, "title": "Йога", "starts_at_ms": at, "duration_min": 60}, business)
    world.store.add("bookings@v1", {"step": "booked", "slot_id": slot, "customer_id": customer}, business)


def policy(world, spec):
    world.store.add("business_admin@v1", {"step": "policy_drafted", "version": 1, "at_ms": NOW - HOUR, "spec": {
        "allowed": [], "forbidden": [], "channels": [], "max_minor": {}, "approval_required": [], "days": 30, **spec}})
    world.store.add("business_admin@v1", {"step": "policy_approved", "version": 1, "at_ms": NOW - HOUR})


def test_booking_reminder_goes_out_once_without_messages_to_the_owner(world):
    book(world, hours=2.5)
    book(world, hours=2.5, business="other", slot="s2", customer="777")
    assert world.tick() == 1 and world.tick(1) == 0
    assert [to for to, _ in world.fx.sent] == ["555"]
    assert world.decided == [("bookings@v1", "dispatch", "b")]


def test_public_event_reminder_goes_out_once_and_refused_one_is_retried(world, monkeypatch):
    from datetime import UTC, datetime

    from application.business_flows import event_channels as ec
    from application.business_flows import public_events as pe

    monkeypatch.setattr(event_consent, "active_businesses", lambda _store, *, tenant_id: {"b": "Студия"})
    now = datetime.fromtimestamp(NOW / 1000, UTC)
    created = pe.create_event(title="Урок", starts_at=datetime.fromtimestamp((NOW + 2 * HOUR) / 1000, UTC), timezone_name="UTC", business_id="b", now=now)
    published = pe.publish(pe.replay([created]), created["event_id"], now=now)
    reg, _ = pe.register(pe.replay([created, published]), slug=created["slug"], name="Анна", email="a@example.org", consent=True, now=now)
    linked = {"step": "pub_registration_customer", "registration_id": reg["registration_id"], "customer_id": "c1"}
    tokens, issued = ec.issue_for_registration(pe.replay([created, published, reg, linked]), reg["registration_id"], now_ms=NOW)
    verified = ec.consume([issued], {}, token=tokens["telegram"], platform="telegram", external_subject="555", now_ms=NOW,
                          registrations=pe.replay([created, published, reg, linked]).registrations)
    for fact in (created, published, reg, linked, issued, verified):
        world.store.add("event_series@v1", fact)
    world.fx.fail = True
    assert world.tick() == 0
    world.fx.fail = False
    assert [world.tick(2), world.tick(2)] == [1, 0]
    assert set(world.decided) == {("event_series@v1", "pub_notices", "b")} and [to for to, _ in world.fx.sent] == ["555", "555"]
    assert [p["state"] for p in flow_payloads(world.store, tenant_id="t", event_type="event_series@v1") if p["step"] == "event_notice"] == ["sent"]


def test_resource_monitor_warns_operator_chats_once_and_retries_only_the_missed_one(world, monkeypatch):
    from tests.unit.business_flows.test_platform_resources import DOWN, GOOD

    answers = [GOOD, DOWN, DOWN, DOWN, GOOD]
    world.fx.read_platform_resources = lambda **_: answers.pop(0)
    monkeypatch.setenv("VISUAL_GATEWAY_URL", "http://gateway")

    def watch():
        world.loop._next_watch = 0.0
        return world.tick(5)

    assert watch() == 0 and world.decided == []  # no operator chats: no monitor and no fallback to the administrators
    monkeypatch.setenv("BAI_RESOURCE_ALERT_CHAT_IDS", "-1001,-1002")
    assert watch() == 1 and world.fx.sent == []
    send = world.fx.send_message

    def one_chat_refuses(**kw):
        world.fx.fail = kw["user_id"] == "-1002"
        return send(**kw)

    world.fx.send_message = one_chat_refuses
    assert watch() == 1
    world.fx.send_message, world.fx.fail = send, False
    assert watch() == 1 and [to for to, _ in world.fx.sent] == ["-1001", "-1002", "-1002"]
    assert watch() == 1 and len(world.fx.sent) == 3
    assert watch() == 1 and [to for to, _ in world.fx.sent[3:]] == ["-1001", "-1002"] and "снова доступен" in world.fx.sent[-1][1]
    assert set(world.decided) == {("business_admin@v1", "platform_watch", "")}
    states = [p for p in flow_payloads(world.store, tenant_id="t", event_type="business_admin@v1") if p["step"] == "platform_resource_state"]
    assert len(states) == 4 and states[-1]["pending"] == []


def test_resource_status_is_for_the_platform_administrator_only(world, monkeypatch):
    from tests.unit.business_flows.test_platform_resources import GOOD

    asked = []
    world.fx.read_platform_resources = lambda **_: asked.append(1) or GOOD
    env = SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c", policy_id="telegram"))
    for user in ("100", "555"):
        handle_business_admin({"tenant_id": "t", "user_id": user, "op": "platform_resources"}, world.fx, env, event_store=world.store, now_ms=NOW)
    assert "Баланс Yandex Cloud: 9000.5 RUB" in world.fx.sent[0][1] and "Доступно только" in world.fx.sent[1][1] and len(asked) == 1


def test_off_by_default_and_silent_without_an_owner(world, monkeypatch):
    book(world, hours=2.5)
    monkeypatch.delenv("ADMIN_USER_IDS")
    assert world.tick() == 0
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    monkeypatch.delenv("BAI_BUSINESS_AUTOMATION_ENABLED")
    assert world.tick() == 0 and world.decided == []


def test_failed_delivery_backs_off_and_new_work_does_not_wait(world):
    book(world, hours=2.5)
    world.fx.fail = True
    for _ in range(8):
        world.tick(1)
    assert len(world.decided) == 4  # minutes 1, 2, 4 and 8
    book(world, hours=2.6, slot="s9", customer="556")
    world.fx.fail = False
    world.tick(1)
    assert {to for to, _ in world.fx.sent} == {"555", "556"}


def test_event_series_needs_the_owner_policy(world):
    book(world, hours=20)
    world.store.add("bookings@v1", {"step": "reminder_sent", "slot_id": "s1", "minutes": 1440, "revision": 1})
    world.store.add("event_series@v1", {"step": "warmup_days", "days": [1]})
    assert ("event_series@v1", "dispatch", "b") not in (world.tick(), world.decided)[1]
    policy(world, {"allowed": ["followup"], "channels": ["telegram"]})
    world.tick(1)
    assert world.decided[-1] == ("event_series@v1", "dispatch", "b") and world.fx.sent[-1][0] == "555"
    assert any(p.get("step") == "series_sent" for p in flow_payloads(world.store, tenant_id="t", event_type="event_series@v1", business_id="b"))


def test_guard_runs_for_a_live_authorization_and_tells_the_owner(world, monkeypatch):
    monkeypatch.setenv("YANDEX_DIRECT_REPORT_TIMEZONE", "Europe/Moscow")
    from application.business_flows import ad_spend_guard as sg
    provider = SimpleNamespace(calls=[])

    def act(*, action, **kw):
        provider.calls.append(action)
        return {"ok": False, "status": "error", "error": "provider_down"} if action == "read_budget" else {"ok": True, "result": {}}

    world.fx.ad_provider_action = act
    auth, fact = _authorization(sg)
    for row in (fact, {"step": "ad_spend_launched", "authorization_id": auth.authorization_id}):
        world.store.add("event_series@v1", row)
    assert world.tick() == 1 and world.decided == [("event_series@v1", "spend_guard", "b")]
    assert provider.calls == ["suspend_ad"] or provider.calls == ["read_budget", "suspend_ad"]
    steps = [p["step"] for p in _facts(world)]
    assert steps.index("ad_spend_stop_queued") < steps.index("ad_spend_stopped")
    assert "Остановлено" in world.fx.sent[-1][1] and world.fx.sent[-1][0] == "100"
    assert world.tick(1) == 0  # nothing live is left


def _facts(world):
    from application.business_flows import event_series as es
    return es.expand(flow_payloads(world.store, tenant_id="t", event_type="event_series@v1", business_id="b"))


def _authorization(sg):
    from datetime import UTC, datetime, timedelta
    now = datetime.fromtimestamp(NOW / 1000, tz=UTC)
    tz = sg.ZoneInfo("Europe/Moscow")
    readout = sg.BudgetReadout(external_account_id="acc", external_campaign_id="7", currency="RUB", strategy="bai-managed:weekly=none",
                               report_date=now.astimezone(tz).date().isoformat(), available_budget_minor=500_000, spent_today_minor=0,
                               minimum_weekly_micros=300_000_000, launch_eligible=True)
    return sg.prepare_authorization(SimpleNamespace(read_budget=lambda *a, **k: readout), {"access_token": "x"}, business_id="b", connection_id="c",
                                    external_account_id="acc", external_campaign_id="7", hard_cap_minor=100_000, daily_cap_minor=10_000,
                                    expires_at=now + timedelta(minutes=5), report_date=readout.report_date, tz=tz, now=now,
                                    env={"BAI_AD_SPEND_CEILING_MINOR": "100000"})


def test_policy_refuses_anything_outside_the_closed_list():
    def state(**job):
        return SimpleNamespace(tenant_id="t", meta={"job": {"user_id": "1", **job}})
    for job in ({"action": "event_series@v1", "op": "spend_launch"}, {"action": "event_series@v1", "op": "spend_consent"},
                {"action": "pay@v1", "op": "dispatch"}, {"action": "bookings@v1", "op": "dispatch", "user_id": ""}):
        with pytest.raises(ValueError, match="automation_job_not_allowed"):
            BusinessAutomationPolicyV1().propose(state(**job))
    assert not any("launch" in op or "consent" in op for _, op in AUTOMATION_JOBS)


def test_scheduled_job_passes_the_real_decision_core_and_executor(tmp_path):
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH"}}
    env = {**keep, **ENV, "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo", "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(tmp_path),
           "BUSINESAIOS_DATA_DIR": str(tmp_path), "BUSINESAIOS_HOME": str(tmp_path / "home"), "RUNTIME_DIR": str(tmp_path / "runtime"),
           "TENANT_ID": "tenant-a", "TELEGRAM_BOT_TOKEN": "100:test", "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(tmp_path / "master.key"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    code = "from tests.integration.test_business_automation_schedule import _full_boot; _full_boot()"
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0 and "AUTOMATION_THROUGH_DECISION_CORE" in result.stdout, result.stdout[-3000:] + result.stderr[-3000:]


def _full_boot():
    from application.organization.registry import OrganizationRegistry
    from main import build_system
    from reliability.idempotency_store import InMemoryIdempotencyStore
    from runtime._internal.effects_clients.telegram_client import TelegramClient
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store
    from runtime.decision_gateway import execute_runtime_decision

    store, store_stack = build_canonical_ontology_event_store(None)
    core, executor, _, _, _, stack, _ = build_system(event_store=store)
    try:
        OrganizationRegistry(event_store=store, idempotency_store=InMemoryIdempotencyStore()).create(
            tenant_id="tenant-a", business_id="b", organization_id="b", name="Студия", idempotency_key="org-b")
        now = int(time.time() * 1000)
        for payload in ({"step": "slot_opened", "slot_id": "s1", "title": "Йога", "starts_at_ms": now + 2 * HOUR, "duration_min": 60},
                        {"step": "booked", "slot_id": "s1", "customer_id": "555"}):
            append_event(store, now, payload)
        outcomes = []

        def run(state):
            outcomes.append(execute_runtime_decision(issuer=core, executor=executor, state=state))
            return outcomes[-1]
        automation = loop.BusinessAutomationLoop(tenant_id="tenant-a", event_store=store, run=run)
        # Telegram is unreachable: the run is a failure, never a silent success.
        assert automation.tick() == 0 and automation.health["failed"] == 1 and not outcomes
        sent = []
        TelegramClient._http_post = lambda self, **kw: sent.append(kw) or {"ok": True, "result": {"message_id": 7, "chat": {"id": 555}}}
        automation._next = 0.0
        assert automation.tick(now_ms=now + 120_000) == 1, automation.health
        assert len(sent) == 1 and "Йога" in str(sent[0])
        archived = executor._archive.get(outcomes[0].decision_id)
        assert archived.decision.policy_id == AUTOMATION_POLICY_ID and archived.decision.action == "bookings@v1"
        automation._next = 0.0
        assert automation.tick(now_ms=now + 400_000) == 0 and len(sent) == 1
        _website_lead(core, executor, store)
        assert len(sent) == 1  # a website form messages nobody
        print("AUTOMATION_THROUGH_DECISION_CORE")
    finally:
        stack.close()
        if store_stack:
            store_stack.close()


def _website_lead(core, executor, store):
    from application.business_flows import public_business_entry as entry
    from application.business_flows.public_business_entry import business_token
    from runtime.integration.public_web_ingress import PublicWebIngress

    web = PublicWebIngress(core=core, executor=executor, event_store=store, tenant_id="tenant-a", owner_user_id="100")
    form = {"name": "Анна", "email": "anna@example.ru", "consent": "yes"}
    status, html, _ = web.business(business_token("b"), {}, form)
    assert status == 200 and "Спасибо" in html, html
    lead, = [p for p in flow_payloads(store, tenant_id="tenant-a", event_type="sales_pipeline@v1", business_id="b") if p["step"] == "lead_inbound"]
    assert lead["customer_id"] and "anna@" not in repr(lead)
    assert web.business(business_token("b"), {}, {**form, "phone": "+79001112233"})[0] == 200  # the same person again: one lead
    entry.DAILY_LEAD_LIMIT = 0  # a refusal by the executor reaches the visitor as a page, not as a crash
    assert web.business(business_token("b"), {}, {**form, "email": "other@example.ru"})[0] == 409


def append_event(store, now, payload):
    store.append_event({"tenant_id": "tenant-a", "user_id": "100", "event_type": "bookings@v1", "timestamp_ms": now, "source": "test",
            "payload": {**payload, "tenant_id": "tenant-a", "business_id": "b"}})
