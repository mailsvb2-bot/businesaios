"""P2-40: prefill process observations from confirmed CRM/order/operation facts (read-only, default OFF)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

import adapters.api.fastapi.business_workspace_process_routes as routes
import application.process_discovery.canonical_adapters as process_adapters
from application.process_discovery.canonical_adapters import CanonicalProcessEvidenceStore
from application.process_discovery.workspace import CanonicalProcessWorkspace
from contracts.event_store import BUSINESS_FACT_EVENT_TYPE

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


class Store:
    def __init__(self, rows):
        self.rows, self.writes = rows, []

    def iter_events(self, *, tenant_id, event_type=None, start_ms=0, limit=None, **_):
        return [r for r in self.rows if r["tenant_id"] == tenant_id and r["event_type"] == event_type]

    def append(self, **kw):  # a suggestion must never write
        self.writes.append(kw)


def _fact(fact_type, *, business="b1", tenant="t1", days_ago=1, **payload):
    at = int((NOW - timedelta(days=days_ago)).timestamp() * 1000)
    return {"tenant_id": tenant, "event_type": BUSINESS_FACT_EVENT_TYPE,
            "payload": {"business_id": business, "fact_type": fact_type, "entity_id": "e", "event_time_ms": at, "payload": payload}}


def test_suggestions_count_only_confirmed_facts_of_this_business_and_window():
    store = Store([
        _fact("lead.created"), _fact("lead.created", days_ago=3), _fact("lead.created", business="b2"),
        _fact("lead.created", tenant="t2"), _fact("lead.created", days_ago=45),
        _fact("order.created"), _fact("message.recorded", direction="inbound"), _fact("message.recorded", direction="outbound"),
        _fact("lead.updated"),
    ])
    rows = CanonicalProcessEvidenceStore(event_store=store, evidence_store=None).suggest_observations(tenant_id="t1", business_id="b1", now=NOW)
    by_key = {row["process_key"]: row for row in rows}
    assert by_key["lead_intake"]["occurrences"] == 2 and by_key["lead_intake"]["source"] == "confirmed_events"
    assert by_key["order_processing"]["occurrences"] == 1
    assert by_key["customer_message_reply"]["occurrences"] == 1  # inbound only
    assert set(by_key) == {"lead_intake", "order_processing", "customer_message_reply"}
    assert by_key["lead_intake"]["last_occurred_at"].startswith("2026-11-17")
    assert store.writes == []


def _client(monkeypatch, store):
    monkeypatch.setattr(routes, "business_owner_scope", lambda **kw: (object(), "t1", "b1"))
    evidence = CanonicalProcessEvidenceStore(event_store=store, evidence_store=None)
    workspace = CanonicalProcessWorkspace(service=None, evidence_source=evidence, blueprint_ledger=None, measurement_source=None)
    router = APIRouter()
    routes.register_business_workspace_process_routes(router=router, auth_bundle=None, workspace=workspace, headless_handlers=None,
                                                      request_idempotency=None, enforce_public_security=lambda **kw: None)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_route_is_off_by_default_and_read_only_when_on(monkeypatch):
    clock = NOW + timedelta(days=30)

    class RouteClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    monkeypatch.setattr(process_adapters, "datetime", RouteClock)
    store = Store([_fact("deal.created", days_ago=0)])
    client = _client(monkeypatch, store)
    monkeypatch.delenv("BAI_PROCESS_AUTO_OBSERVATIONS_ENABLED", raising=False)
    assert client.get("/business-workspace/process-observations/suggestions").status_code == 404
    monkeypatch.setenv("BAI_PROCESS_AUTO_OBSERVATIONS_ENABLED", "1")
    response = client.get("/business-workspace/process-observations/suggestions")
    assert response.status_code == 200
    body = response.json()
    assert (body["tenant_id"], body["business_id"]) == ("t1", "b1")
    assert body["writes"] == "owner_confirms_each"
    assert [row["process_key"] for row in body["suggestions"]] == ["deal_followup"]

    clock += timedelta(milliseconds=1)
    response = client.get("/business-workspace/process-observations/suggestions")
    assert response.status_code == 200
    assert response.json() == {
        "tenant_id": "t1", "business_id": "b1", "suggestions": [], "status": "no_confirmed_events", "writes": "owner_confirms_each",
    }
    assert store.writes == []


def test_panel_keeps_manual_input_and_only_prefills():
    src = (Path(__file__).resolve().parents[3] / "frontend" / "src")
    panel = (src / "DiscoverBuildMeasurePanel.jsx").read_text(encoding="utf-8")
    app = (src / "App.jsx").read_text(encoding="utf-8")
    assert "Заполнить из подтверждённых данных" in panel and "введите факт вручную" in panel
    assert "Сохранить факт" in panel  # manual submit stays the only writer
    assert "applySuggestion" in panel and "onRecordObservation" not in panel.split("function applySuggestion")[1].split("\n  }\n")[0]
    assert "onLoadSuggestions={PROCESS_AUTO_OBSERVATIONS ? loadProcessSuggestions : undefined}" in app
