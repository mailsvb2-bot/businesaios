"""P3-47: real launch = ad draft -> owner approval of the exact weekly cap -> executor publish, all as
business_admin@v1 ops through /actions/execute; gated on connector production_ready + write + verify and
BAI_PROMOTION_APPLY_ENABLED (default OFF). Yandex Direct stays production_ready=False."""
from __future__ import annotations

from pathlib import Path

import pytest

from application.business_flows import ad_proposals as ap
from application.business_flows import admin as ad
from headless.acquisition_execution import promotion_apply_plan, promotion_launch_preview
from interfaces.ads.registry import CONNECTORS

ROOT = Path(__file__).resolve().parents[3]
READY = {"yandex_direct": {**CONNECTORS["yandex_direct"], "production_ready": True}}
AD = {"title": "Консультация", "text": "Запишитесь онлайн", "url": "https://example.org/book"}
PLAN_INPUT = {"target_customers": 10, "total_budget": 1000, "daily_budget": 100, "target_days": 30, "cost_per_entry": 2,
              "gross_margin_ltv": 300, "expected_monthly_margin_per_customer": 20,
              "stages": [{"name": "lead_to_customer", "conversion_rate": 0.1, "avg_stage_days": 7, "touchpoints": 1}]}


def _preview(connectors):
    return promotion_launch_preview(plan={"feasible": True, "recommended_daily_budget": 1000.0}, sustainable=True,
                                    provider="yandex_direct", connectors=connectors)


def test_yandex_is_not_marked_production_ready_and_blocks_the_plan():
    assert CONNECTORS["yandex_direct"]["production_ready"] is False
    with pytest.raises(PermissionError):
        promotion_apply_plan(preview=_preview(CONNECTORS), ad=AD, min_weekly_minor=30000)


def test_plan_steps_bind_the_exact_cap_and_execute_through_the_governed_handler(monkeypatch):
    plan = promotion_apply_plan(preview=_preview(READY), ad=AD, min_weekly_minor=30000)
    assert plan["action_type"] == "business_admin@v1" and plan["next_boundary"] == "/actions/execute"
    assert plan["execution_allowed"] is False and plan["spend_authorized"] is False
    assert [o["op"] for o in plan["operations"]] == ["ad_draft", "ad_consent", "approve", "ad_publish"]
    with pytest.raises(ValueError, match="below_minimum"):
        promotion_apply_plan(preview=_preview(READY), ad=AD, min_weekly_minor=10**9)
    # Replay the same ops the executor handler runs (business_flow_ops._ads / decide_approval).
    facts = [ap.draft(plan["operations"][0]["arg"])]
    facts.append(ap.consent(ap.replay(facts), plan["operations"][1]["arg"], min_weekly_minor=30000))
    assert facts[-1]["approval_id"] == plan["approval_id"] and facts[-1]["title"] == plan["approval_title"]
    assert facts[-1]["amount_minor"] == plan["weekly_cap_minor"] == 700_000
    draft = ap.replay(facts)[plan["draft_id"]]
    text, fact = ap.publish_decision(draft, ad.replay(facts).approvals, production_ready=True)
    assert fact is None and "не одобрено" in text  # no owner approval yet -> nothing happens
    facts.append(ad.decide_approval(ad.replay(facts), "approve", plan["operations"][2]["arg"]))
    approvals = ad.replay(facts).approvals
    monkeypatch.delenv("BAI_PROMOTION_APPLY_ENABLED", raising=False)
    with pytest.raises(PermissionError, match="not_wired"):
        ap.publish_decision(draft, approvals, production_ready=True)
    _, blocked = ap.publish_decision(draft, approvals, production_ready=False)
    assert blocked["step"] == "ad_publish_blocked"
    monkeypatch.setenv("BAI_PROMOTION_APPLY_ENABLED", "1")
    _, fact = ap.publish_decision(draft, approvals, production_ready=True)
    assert fact["step"] == "ad_publish_authorized" and fact["weekly_cap_minor"] == 700_000
    assert fact["gateway"] == "bootstrap.ads_write_gateway.submit_reviewed_ad_publication"
    assert ap.replay([*facts, fact])[plan["draft_id"]].status == "publish_authorized"
    assert ap.publish_decision(ap.replay([*facts, fact])[plan["draft_id"]], approvals, production_ready=True)[1] is None


def _client(monkeypatch):
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    import adapters.api.fastapi.business_workspace_acquisition_routes as routes

    monkeypatch.setattr(routes, "business_owner_scope", lambda **_: (type("P", (), {"actor_id": "owner-1"})(), "t1", "b1"))
    monkeypatch.setenv("BAI_PROMOTION_LAUNCH_ENABLED", "1")
    router = APIRouter()
    routes.register_business_workspace_acquisition_routes(router=router, auth_bundle=None)
    app = FastAPI()
    app.include_router(router)
    return routes, TestClient(app)


def test_route_apply_requires_flag_and_verified_connector(monkeypatch):
    routes, client = _client(monkeypatch)
    body = {"plan_input": PLAN_INPUT, "mode": "apply", "ad": AD}
    monkeypatch.setenv("BAI_PROMOTION_APPLY_ENABLED", "1")
    real = client.post("/business-workspace/acquisition-plan/launch", json=body)
    assert real.status_code == 409 and real.json()["detail"]["error"] == "promotion_apply_blocked"
    monkeypatch.setattr(routes, "CONNECTORS", READY)
    import headless.acquisition_execution as he
    monkeypatch.setattr(he, "promotion_launch_preview", lambda **kw: _preview(READY))
    ok = client.post("/business-workspace/acquisition-plan/launch", json=body)
    assert ok.status_code == 200, ok.text
    assert ok.json()["actor_id"] == "owner-1" and ok.json()["operations"][-1]["op"] == "ad_publish"
    monkeypatch.delenv("BAI_PROMOTION_APPLY_ENABLED", raising=False)
    off = client.post("/business-workspace/acquisition-plan/launch", json=body)
    assert off.status_code == 409 and off.json()["detail"]["error"] == "promotion_apply_requires_governed_approval"


def test_ui_runs_steps_via_actions_execute_behind_flag():
    ui = (ROOT / "frontend/src/AcquisitionPlanner.jsx").read_text(encoding="utf-8")
    assert 'VITE_BAI_PROMOTION_APPLY === "true"' in ui and "onExecute" in ui and "owner_approves_exact_cap" in ui
    app = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "onExecute={(body, key) => postJson(actionExecuteUrl" in app


def test_promotion_plan_draft_id_matches_existing_owner_for_the_selected_business():
    from headless.acquisition_execution import promotion_apply_plan

    data = {"preview": {"provider": "yandex_direct", "weekly_cap_minor": 50_000},
            "ad": {"title": "Семинар", "text": "Запись", "url": "https://example.org/book"},
            "min_weekly_minor": 30_000}
    a, b = [promotion_apply_plan(**data, business_id=scope) for scope in ("a", "b")]
    assert a["draft_id"] != b["draft_id"] and a["approval_id"] != b["approval_id"]
    assert a["draft_id"] == ap.draft(a["operations"][0]["arg"], business_id="a")["draft_id"]
    assert a["operations"][-1]["arg"] == a["draft_id"]
    assert not a["execution_allowed"] and not a["spend_authorized"] and not a["provider_contacted"]
