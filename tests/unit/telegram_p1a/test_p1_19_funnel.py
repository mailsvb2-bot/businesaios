"""P1-19: normalized funnel — won / lost / stale and per-stage conversion per source."""

from __future__ import annotations

from functools import partial
from types import SimpleNamespace

from application.business_flows import cockpit_sales as sales_center
from runtime.handler_impl.domains.business_flow_ops import handle_sales_pipeline

DAY = 86_400_000
NOW = 1_800_000_000_000


def _rows(*items):
    return [(ts, p) for ts, p in items]


def test_pipeline_funnel_counts_observed_stage_won_lost_and_stale():
    rows = _rows(
        (NOW - 30 * DAY, {"step": "lead_added", "lead_id": "a"}),
        (NOW - 29 * DAY, {"step": "lead_event", "lead_id": "a", "event": "contact", "stage": "engaged"}),
        (NOW - 28 * DAY, {"step": "lead_event", "lead_id": "a", "event": "need", "stage": "need_known"}),
        (NOW - 27 * DAY, {"step": "lead_event", "lead_id": "a", "event": "declined", "stage": "lost"}),
        (NOW - 2 * DAY, {"step": "lead_inbound", "lead_id": "b"}),
        (NOW - DAY, {"step": "lead_event", "lead_id": "b", "event": "paid", "stage": "won"}),
        (NOW - 20 * DAY, {"step": "lead_added", "lead_id": "c"}),
        (NOW - 1, {"step": "lead_note", "lead_id": "ghost"}),  # unknown lead: ignored
    )
    f = sales_center.pipeline_funnel(rows, now_ms=NOW)
    assert (f["won"], f["lost"], f["open"], f["stale"]) == (1, 1, 1, 1)
    assert f["reached"]["engaged"] == 2 and f["reached"]["need_known"] == 1 and f["reached"]["won"] == 1
    first = f["stage_conversion"][0]
    assert first == {"from": "discovered", "to": "engaged", "reached": 2, "base": 3, "rate": round(2 / 3, 4)}
    assert f["win_rate"] == 0.5
    assert f["basis"] == "observed_stages" and f["reached"]["qualified"] == f["reached"]["checkout"] == 0
    assert f["stage_conversion"][-1] == {"from": "checkout", "to": "won", "reached": 0, "base": 0, "rate": None}
    assert f["loss_stages"]["need_known"] == 1 and sum(f["loss_stages"].values()) == 1
    assert sales_center.pipeline_funnel([], now_ms=NOW) is None


def test_deal_funnel_maps_provider_stages_and_reports_unmapped():
    def d(stage, upd=NOW, status="active"):
        return SimpleNamespace(stage_key=stage, updated_at_ms=upd, lifecycle_status=status)
    deals = [d("appointmentscheduled", NOW - 30 * DAY), d("contractsent"), d("closedwon"), d("closedlost"),
             d("custom_stage_42"), d("closedwon", status="archived")]
    f = sales_center.deal_funnel(deals, provider_key="hubspot", now_ms=NOW)
    assert (f["won"], f["lost"], f["open"], f["stale"], f["unmapped"]) == (1, 1, 2, 1, 1)
    assert f["reached"]["checkout"] == 2 and f["reached"]["won"] == 1 and f["basis"] == "current_stage"
    assert sales_center.normalize_stage("hubspot", "ClosedWon") == "won"
    assert sales_center.normalize_stage("unknown_crm", "closedwon") is None
    assert sales_center.deal_funnel([], provider_key="hubspot", now_ms=NOW) is None


def test_sources_carry_the_funnel_from_the_real_pipeline(flow):
    import entrypoints.api.provider_admin_route_handlers as mod

    run = partial(flow.run, partial(handle_sales_pipeline, now_ms=NOW))
    run(op="add", arg="Анна | сайт", business_id="b1")
    lead_id = flow.store.events[-1]["payload"]["lead_id"]
    run(op="event", arg="1 contact", business_id="b1")
    run(op="event", arg="1 paid", business_id="b1")

    class H(mod.ProviderAdminRouteHandlers):
        def list_provider_catalog(self, **_):
            return {"providers": []}

    out = H(customer_event_store=flow.store).get_sales_sources(tenant_id="t1", business_id="b1")
    funnel = out["sources"][0]["funnel"]
    assert funnel["won"] == 1 and funnel["reached"]["engaged"] == 1 and lead_id


def test_owner_sales_api_and_strategy_share_actual_flow_evidence(flow, monkeypatch):
    import time

    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    import adapters.api.fastapi.business_workspace_provider_routes as routes
    from core.growth.strategy.signals import build_signals
    from entrypoints.api.provider_admin_route_handlers import ProviderAdminRouteHandlers

    now = int(time.time() * 1000)
    run = partial(flow.run, partial(handle_sales_pipeline, now_ms=now))
    for label in ("А", "Б", "В"):
        run(op="add", arg=f"{label} | vk", business_id="b1")
        lead_id = flow.store.events[-1]["payload"]["lead_id"]
        run(op="event", arg=f"{lead_id} contact", business_id="b1")
        run(op="event", arg=f"{lead_id} declined", business_id="b1")
    for idx, event in enumerate(flow.store.events):
        event["timestamp_ms"] = now - 1000 + idx

    class Handlers(ProviderAdminRouteHandlers):
        def list_provider_catalog(self, **_):
            return {"providers": []}

    monkeypatch.setattr(routes, "_workspace_scope", lambda **_: (None, "t1", "b1"))
    monkeypatch.setenv("BAI_SALES_CENTER_SOURCES_ENABLED", "1")
    router, app = APIRouter(), FastAPI()
    routes.register_business_workspace_provider_routes(router=router, auth_bundle=None,
        provider_admin_handlers=Handlers(customer_event_store=flow.store))
    app.include_router(router)
    response = TestClient(app).get("/business-workspace/sales-sources")
    assert response.status_code == 200
    funnel = response.json()["sources"][0]["funnel"]
    strategy = build_signals(flow.store, tenant_id="t1", business_id="b1").sales_funnel
    assert funnel["loss_stages"] == strategy["loss_stages"]
    assert funnel["loss_stages"]["engaged"] == 3


def test_recorded_win_and_reopened_loss_do_not_create_unobserved_funnel_transitions():
    from core.growth.strategy.signals import _sales_counts, pipeline_states

    def row(lid, step, stage=None, at=NOW):
        return at, {"lead_id":lid, "step":step, "stage":stage}
    rows = [row("direct", "lead_added"), row("direct", "lead_event", "won"),
            row("normal", "lead_inbound"), row("normal", "lead_event", "need_known"),
            row("normal", "lead_event", "qualified"), row("normal", "lead_event", "offer_presented"),
            row("normal", "lead_event", "checkout"), row("normal", "lead_event", "won"),
            row("reopened", "lead_inbound"), row("reopened", "lead_event", "need_known"),
            row("reopened", "lead_event", "qualified"), row("reopened", "lead_event", "lost"),
            row("reopened", "lead_reopened"), row("reopened", "lead_event", "lost"),
            row("late", "lead_inbound"), row("late", "lead_event", "lost"), row("late", "lead_event", "won"),
            row("old", "lead_inbound"), row("old", "lead_event", "won"),
            row("old", "lead_added", at=NOW-DAY)]
    funnel = sales_center.pipeline_funnel(rows[:-3], now_ms=NOW)
    counts = _sales_counts(pipeline_states(rows, cohort_start=NOW))
    assert funnel["won"] == counts["won"] == 3 and funnel["lost"] == counts["lost"] == 1
    assert funnel["reached"]["checkout"] == counts["checkout"] == 1
    assert funnel["reached"]["qualified"] == counts["qualified"] == 2
    assert funnel["stage_conversion"][-1] == {"from":"checkout", "to":"won", "reached":1, "base":1, "rate":1.0}
    assert funnel["loss_stages"]["engaged"] == 1 and funnel["loss_stages"]["qualified"] == 0
    assert counts["discovered"] == 4 and counts["engaged"] == 3
    assert _sales_counts({})["qualification_percent"] is None
