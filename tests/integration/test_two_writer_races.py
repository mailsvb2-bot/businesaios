"""Bot and web API write at the same moment (donor scripts/probe_postgres_*): one outcome wins, the other hears the truth."""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.business_flows import ad_spend_guard as sg
from application.business_flows import automation_policy as ap
from application.business_flows import bookings as bk
from application.business_flows import event_series as es
from application.business_flows.projection import flow_payloads
from runtime.handler_impl.domains.business_flow_ops import handle_bookings, handle_event_series
from runtime.platform.event_store.postgres_event_store import PostgresEventStore
from runtime.platform.event_store.sqlite_event_store import SqliteEventStore

NOW = 1_800_000_000_000
H = 3_600_000


class Effects:
    """The executor's durable part over a real store; ``pause`` lets both writers read the same past first."""

    def __init__(self, store, pause=None, act=None, clock=0):
        self.store, self.pause, self.sent, self.clock = store, pause, [], clock
        self.ad_provider_action = act

    def track_event(self, *, event_type, payload, user_id, **_):
        if self.pause:
            pause, self.pause = self.pause, None
            pause.wait(timeout=20)
        self.store.append_event(dict(tenant_id=payload["tenant_id"], event_type=event_type, source="test", user_id=str(user_id), decision_id="d",
                                     correlation_id="c", payload=payload, timestamp_ms=int(time.time() * 1000) + self.clock, event_id=uuid4().hex))
        return {"ok": True}

    def send_message(self, **kw):
        if kw.get("track_event_type"):
            self.track_event(event_type=kw["track_event_type"], payload=kw["track_payload"], user_id=kw["user_id"])
        self.sent.append(kw["text"])
        return {"ok": True, "router_evidence": {"source": "telegram", "message_id": 1}}


@pytest.fixture(params=["sqlite", "postgres"])
def world(request, tmp_path, monkeypatch):
    dsn = os.getenv("BAI_TEST_EVENT_SCHEDULE_POSTGRES_DSN")
    if request.param == "postgres" and not dsn:
        pytest.skip("isolated PostgreSQL DSN not supplied")
    monkeypatch.setenv("ADMIN_USER_IDS", "100")
    tenant = "race-" + uuid4().hex

    def factory():
        return PostgresEventStore(dsn, enabled=True) if request.param == "postgres" else SqliteEventStore(str(tmp_path / "events.db"))

    env = SimpleNamespace(decision=SimpleNamespace(decision_id="d", correlation_id="c"))

    def run(handler, *, pause=None, act=None, user="100", now=NOW, **body):
        with factory() as store:
            fx = Effects(store, pause, act)
            handler({"tenant_id": tenant, "user_id": user, **body}, fx, env, event_store=store, now_ms=now)
            return fx.sent[-1]

    def facts(kind):
        with factory() as store:
            return flow_payloads(store, tenant_id=tenant, event_type=kind)

    def add(kind, payload, clock=0):
        with factory() as store:
            Effects(store, clock=clock).track_event(event_type=kind, payload={"tenant_id": tenant, **payload}, user_id="100")

    return SimpleNamespace(run=run, facts=facts, add=add, tenant=tenant)


def _pair(*jobs):
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return [f.result(timeout=60) for f in [pool.submit(job) for job in jobs]]


def test_two_customers_never_hold_one_slot(world):
    world.run(handle_bookings, op="add_slot", arg="2027-01-20 15:00 60 Разбор")
    gate = threading.Barrier(2)
    answers = _pair(*[lambda u=u: world.run(handle_bookings, op="book", arg="1", user=u, pause=gate) for u in ("201", "202")])
    assert sorted("Вы записаны" in a for a in answers) == [False, True] and any("Запись изменилась" in a for a in answers)


def test_a_confirmed_booking_survives_a_later_write_with_an_earlier_clock(world):
    world.run(handle_bookings, op="add_slot", arg="2027-01-20 15:00 60 Разбор")
    slots = bk.replay(world.facts("bookings@v1"))
    late = bk.book(slots, next(iter(slots.values())), customer_id="202", now_ms=NOW)
    assert "Вы записаны" in world.run(handle_bookings, op="book", arg="1", user="201")
    world.add("bookings@v1", late, clock=-60_000)  # another machine, whose clock is behind
    assert [s.customer_id for s in bk.replay(world.facts("bookings@v1")).values()] == ["201"]


def test_one_customer_never_holds_two_slots_at_one_time(world):
    for title in ("А", "Б"):
        world.run(handle_bookings, op="add_slot", arg=f"2027-01-20 15:00 60 {title}")
    gate = threading.Barrier(2)
    answers = _pair(*[lambda n=n: world.run(handle_bookings, op="book", arg=n, user="201", pause=gate) for n in ("1", "2")])
    assert sorted("Вы записаны" in a for a in answers) == [False, True]


def test_concurrent_policy_drafts_keep_one_version(world):
    seen = ap.replay(world.facts("business_admin@v1"))
    drafts = [ap.draft(seen, f"allow=followup | channels={c}", now_ms=NOW) for c in ("telegram", "vk")]
    _pair(*[lambda d=d: world.add("business_admin@v1", d) for d in drafts])
    assert [p.version for p in ap.replay(world.facts("business_admin@v1"))] == [1]


def _spend(world, monkeypatch):
    for name in ("BAI_AD_SPEND_PROVIDER_ENABLED", "BAI_AD_SPEND_MUTATIONS_ENABLED"):
        monkeypatch.setenv(name, "1")
    auth = SimpleNamespace(authorization_id="a1", external_campaign_id="camp1")
    monkeypatch.setattr(sg, "authorizations_replay", lambda payloads: {"a1": auth})
    monkeypatch.setattr(sg, "with_status", lambda payloads, a: SimpleNamespace(**{**vars(a), "status": "launching"}))
    monkeypatch.setattr(sg, "revoke_consent", lambda payloads, a, **kw: [{"step": "ad_spend_stop_queued", "authorization_id": "a1"}])
    monkeypatch.setattr(sg, "current_launch_authorization", lambda *a, **kw: SimpleNamespace(
        authorization_id="a1", external_campaign_id="camp1", hard_cap_minor=1, daily_cap_minor=1, consent=SimpleNamespace(external_account_id="x")))
    monkeypatch.setattr(sg, "fresh_snapshot", lambda *a, **kw: (None, None))
    monkeypatch.setattr(sg, "runtime_guard", lambda *a: SimpleNamespace(allowed=True, reason=""))
    monkeypatch.setattr(sg, "report_timezone", lambda: UTC)
    world.add("event_series@v1", {"step": "ad_spend_launch_queued", "authorization_id": "a1"})


def test_a_stop_during_a_launch_always_ends_stopped(world, monkeypatch):
    _spend(world, monkeypatch)
    calls, launching, stop_heard = [], threading.Event(), threading.Event()

    def act(*, action, **_):
        calls.append(action)
        if action == "configure_budget":
            launching.set()
            stop_heard.wait(timeout=20)
        return {"ok": True, "status": "applied", "result": {}}

    def stop():
        launching.wait(timeout=20)
        try:
            return world.run(handle_event_series, op="spend_stop", arg="a1", act=act)
        finally:
            stop_heard.set()

    _, stopped = _pair(lambda: world.run(handle_event_series, op="spend_process", act=act), stop)
    assert "Запрос в очереди" in stopped
    assert calls == ["configure_budget", "moderate_ad", "suspend_ad"]  # money stops last, and the stop is never lost
    steps = [p["step"] for p in es.expand(world.facts("event_series@v1"))]
    assert steps.index("ad_spend_launched") < steps.index("ad_spend_stopped")


def test_two_workers_launch_once(world, monkeypatch):
    _spend(world, monkeypatch)
    calls, gate = [], threading.Barrier(2)

    def act(*, action, **_):
        calls.append(action)
        return {"ok": True, "status": "applied", "result": {}}

    def work():
        gate.wait(timeout=20)
        return world.run(handle_event_series, op="spend_process", act=act)

    _pair(work, work)
    assert calls == ["configure_budget", "moderate_ad"]


def test_lease_of_a_dead_process_expires(monkeypatch, tmp_path):
    with SqliteEventStore(str(tmp_path / "e.db")) as store:
        key = "ad_spend:lease:v1:b"
        store.compare_and_set_setting(tenant_id="t", key=key, expected=None, value={"holder": "dead", "until": int(datetime.now(UTC).timestamp()) + 60})
        with sg.provider_lease(store, tenant_id="t", business_id="b", holder="x") as held:
            assert held is False
        monkeypatch.setattr(sg.time, "time", lambda: (datetime.now(UTC) + timedelta(seconds=61)).timestamp())
        with sg.provider_lease(store, tenant_id="t", business_id="b", holder="x") as held:
            assert held is True
        assert store.get_setting(tenant_id="t", key=key)["until"] == 0


def test_queue_of_another_business_is_never_run_with_this_account(world, monkeypatch):
    _spend(world, monkeypatch)
    monkeypatch.setattr(sg, "authorizations_replay", lambda payloads: {"mine": SimpleNamespace(authorization_id="mine")})
    calls = []
    assert "Очередь пуста" in world.run(handle_event_series, op="spend_process", act=lambda **kw: calls.append(kw) or {"ok": True})
    assert calls == []
