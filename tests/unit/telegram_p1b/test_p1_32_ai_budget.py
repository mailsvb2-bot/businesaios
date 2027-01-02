"""P1-32: owner AI spend/limits page over the single budget owner core.llm.budget (read-only)."""

from __future__ import annotations

import time
from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.business_workspace_provider_routes as routes
from core.admin.read_models.analytics_dashboard import ai_budget_overview
from core.llm.budget import BudgetCaps
from core.telemetry.trace_utils import day_key_utc
from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers

NOW = int(time.time() * 1000)


class Store:
    def __init__(self, events, pending=None):
        self.events, self.pending, self.writes = events, pending, []

    def iter_events(self, *, tenant_id, event_type=None, event_types=None, user_id=None, start_ms=None, end_ms=None, **_):
        kinds = set(event_types or ()) | ({event_type} if event_type else set())
        return [e for e in self.events if e["tenant_id"] == tenant_id and (not kinds or e["event_type"] in kinds)
                and (user_id is None or e["user_id"] == user_id)]

    def get_setting(self, *, tenant_id, key):
        return self.pending if key == f"llm:pending:v1:{day_key_utc()}" else None

    def compare_and_set_setting(self, **kw):  # must never be called by a read model
        self.writes.append(kw)
        return False


def _ev(kind, user="u1", tenant="t1", **payload):
    if kind == "llm_completed" and type(payload.get("total_tokens")) is int:  # main's budget owner validates completions
        payload = {"request_id": f"r-{user}-{payload['total_tokens']}", "provider": "yandexgpt", "model": "yandexgpt-lite",
                   "prompt_tokens": 0, "completion_tokens": payload["total_tokens"], **payload}
    return {"tenant_id": tenant, "event_type": kind, "user_id": user, "ts_iso": "2026-11-18T10:00:00Z", "payload": payload}


def test_daily_caps_spend_reservations_errors_without_period_caps():
    store = Store([_ev("llm_completed", total_tokens=1000), _ev("llm_completed", "u2", total_tokens=3000),
                   _ev("llm_completed", tenant="other", total_tokens=99999),
                   _ev("llm_failed", provider="yandexgpt", error_code="timeout"), _ev("llm_budget_blocked", provider="gigachat")],
                  pending={"pending": {"r1": {"user_id": "u1", "tokens": 500}}})
    view = ai_budget_overview(store, tenant_id="t1", caps=BudgetCaps(), now_ms=NOW)
    day = view["periods"][0]
    assert day["period"] == "day"  # week/month rows appear only when configured in main's policy
    assert day["spent_tokens"] == 4000 and day["tenant_cap"] == 250_000 and day["user_cap"] == 12_000
    assert view["reserved_tokens"] == 500 and day["remaining_tokens"] == 250_000 - 4500
    assert view["calls_today"] == 2 and view["errors_today"]["llm_failed"] == 1 and view["errors_today"]["llm_budget_blocked"] == 1
    assert view["top_users_today"][0] == {"user_id": "u2", "tokens": 3000}
    assert view["recent_errors"][0]["provider"] == "gigachat" and view["available"] is True
    assert store.writes == []  # read-only


def test_corrupt_spend_is_shown_as_unknown_not_zero():
    view = ai_budget_overview(Store([_ev("llm_completed", total_tokens="x")]), tenant_id="t1", caps=BudgetCaps(), now_ms=NOW)
    assert view["available"] is False and view["periods"][0]["spent_tokens"] is None


def test_period_caps_are_shown_when_the_budget_owner_has_them(monkeypatch):
    class Caps(BudgetCaps):  # shape of bai-prs 0004 BudgetCaps.periods()
        def periods(self):
            return (("day", 100, 10), ("week", 500, 50))

    import core.llm.budget as budget
    monkeypatch.setattr(budget.EventStoreDailyTokenBudget, "_sum", lambda self, *, tenant_id, user_id, period="day", day=None: (7 if period == "day" else 70, 0))
    view = ai_budget_overview(Store([]), tenant_id="t1", caps=Caps(), now_ms=NOW)
    assert [(p["period"], p["spent_tokens"], p["tenant_cap"]) for p in view["periods"]] == [("day", 7, 100), ("week", 70, 500)]
    assert view["period_caps_supported"] is True


def test_handler_and_flagged_route(monkeypatch):
    assert ProviderAdminRouteHandlers(customer_event_store=None).get_ai_budget(tenant_id="t1")["available"] is False
    monkeypatch.setattr(routes, "_workspace_scope", lambda **_: (SimpleNamespace(actor_id="o"), "t1", "b1"))
    seen = {}
    handlers = SimpleNamespace(get_ai_budget=lambda **kw: seen.update(kw) or {"periods": []})
    router = APIRouter()
    routes.register_business_workspace_provider_routes(router=router, auth_bundle=None, provider_admin_handlers=handlers)
    app = FastAPI()
    app.include_router(router)
    http = TestClient(app)
    monkeypatch.delenv("BAI_WEB_AI_BUDGET_ENABLED", raising=False)
    assert http.get("/business-workspace/ai-budget").status_code == 404
    monkeypatch.setenv("BAI_WEB_AI_BUDGET_ENABLED", "1")
    assert http.get("/business-workspace/ai-budget").json() == {"periods": []} and seen == {"tenant_id": "t1"}


def test_period_budget_projection_follows_owner_across_calendar_windows():
    from datetime import UTC, datetime

    from core.llm.budget import EventStoreDailyTokenBudget
    from runtime.platform.event_store.memory_event_store import MemoryEventStore

    day = "2027-01-06"
    now = int(datetime(2027, 1, 6, 12, tzinfo=UTC).timestamp() * 1000)
    store = MemoryEventStore()
    caps = BudgetCaps(tenant_tokens_per_day=100, user_tokens_per_day=100,
                      tenant_tokens_per_week=500, user_tokens_per_week=500,
                      tenant_tokens_per_month=1000, user_tokens_per_month=1000)
    pending = {"revision": 3, "pending": {
        "yesterday": {"day": "2027-01-05", "user_id": "u1", "tokens": 80},
        "prior-week": {"day": "2027-01-02", "user_id": "u1", "tokens": 150},
        "prior-month": {"day": "2026-12-31", "user_id": "u1", "tokens": 500}}}
    key = "llm:pending:v2"
    store.set_setting(tenant_id="t1", key=key, value=pending)
    budget = EventStoreDailyTokenBudget(event_store=store, caps=caps)
    expected = budget.pending_by_period(tenant_id="t1", user_id="", day=day)
    assert expected == {"day": (0, 0), "week": (80, 0), "month": (230, 0)}
    view = ai_budget_overview(store, tenant_id="t1", caps=caps, now_ms=now)
    assert [(p["period"], p["reserved_tokens"], p["remaining_tokens"], p["used_pct"]) for p in view["periods"]] == [
        ("day", 0, 100, 0), ("week", 80, 420, 16), ("month", 230, 770, 23)]
    assert view["reserved_tokens"] == 0 and view["available"]
    assert store.get_setting(tenant_id="t1", key=key) == pending
    assert ai_budget_overview(store, tenant_id="foreign", caps=caps, now_ms=now)["reserved_tokens"] == 0

    # Legacy claims in a still-current week/month remain in the canonical read.
    another = MemoryEventStore()
    another.set_setting(tenant_id="t1", key="llm:pending:v1:2027-01-05",
                        value={"pending": {"yesterday": {"user_id": "u1", "tokens": 80}}})
    legacy = ai_budget_overview(another, tenant_id="t1", caps=caps, now_ms=now)
    assert [p["reserved_tokens"] for p in legacy["periods"]] == [0, 80, 80]

    # Malformed and contradictory reservations must not imply a known remainder.
    store.set_setting(tenant_id="t1", key="llm:pending:v1:2027-01-05",
                      value={"pending": {"duplicate": {"user_id": "u1", "tokens": 20}}})
    corrupt = ai_budget_overview(store, tenant_id="t1", caps=caps, now_ms=now)
    assert not corrupt["available"] and corrupt["reserved_tokens"] is None
    assert all(p["reserved_tokens"] is None and p["remaining_tokens"] is None and p["used_pct"] is None
               for p in corrupt["periods"])
    assert store.get_setting(tenant_id="t1", key=key) == pending
