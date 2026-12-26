"""Fail-closed validation before entering the canonical advertising scene agent."""
from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from adapters.api.fastapi import business_workspace_commercial_routes as routes
from core.growth.ads.creative import pipeline


@pytest.mark.parametrize("headline,description", [
    ("", "description"),
    ("   ", "description"),
    (None, "description"),
    (123, "description"),
    ("headline", ""),
    ("headline", "   "),
    ("headline", None),
    ("headline", ["not text"]),
])
def test_malformed_creative_brief_rejected_before_llm(monkeypatch, headline, description):
    monkeypatch.setattr(routes, "business_owner_scope",
                        lambda **kw: ("owner", "tenant-test", "business-test"))
    monkeypatch.setattr(pipeline, "visual_scene_breakdown",
                        lambda *args, **kwargs: pytest.fail("LLM invoked for invalid brief"))

    router = APIRouter()
    routes.register_business_workspace_commercial_routes(
        router=router, auth_bundle=object(), purchases=object(),
        scene_agent=object(),
    )
    app = FastAPI()
    app.include_router(router)
    valid = dict(
        campaign_id="campaign-test", headline=headline, description=description,
        brand_context="Brand", campaign_goal="awareness",
        kind="image", formats=["square"], use_ai=True,
    )
    with TestClient(app) as client:
        response = client.post(
            "/business-workspace/commercial/advertising/creatives/prepare",
            json=valid,
        )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "advertising_brief_invalid"

@pytest.mark.parametrize("changes", [
    {"headline": "x" * 161}, {"description": "x" * 501},
    {"campaign_id": ""}, {"campaign_goal": "x" * 281}, {"brand_context": "x" * 4001},
    {"formats": ["square", "square"]}, {"formats": ["unknown"]}, {"formats": [[]]},
    {"kind": "audio"}, {"country_code": "Russia"}, {"country_code": None},
    {"use_ai": "true"}, {"use_ai": 1}, {"use_ai": None},
    {"provider": "arbitrary"}, {"spend_authorized": True},
])
def test_entire_brief_validated_before_optional_scene_call(monkeypatch, changes):
    monkeypatch.setattr(routes, "business_owner_scope",
                        lambda **kw: ("owner", "tenant-test", "business-test"))
    monkeypatch.setattr(pipeline, "visual_scene_breakdown",
                        lambda *args, **kwargs: pytest.fail("LLM invoked for invalid brief"))
    router = APIRouter()
    routes.register_business_workspace_commercial_routes(router=router, auth_bundle=object(),
        purchases=object(), scene_agent=object())
    app = FastAPI()
    app.include_router(router)
    valid = dict(campaign_id="campaign-test", headline="Title", description="Description",
        brand_context="Brand", campaign_goal="awareness", kind="image", formats=["square"], use_ai=True)
    with TestClient(app) as client:
        response = client.post("/business-workspace/commercial/advertising/creatives/prepare",
            json={**valid, **changes})
    assert response.status_code == 422, response.text


def test_scope_revoked_during_pure_preview_does_not_return_foreign_draft(monkeypatch):
    from fastapi import HTTPException

    from application.visual_creative_semantics import phase18_advertising_studio as studio
    active = True
    def authorize(**kwargs):
        if not active:
            raise HTTPException(status_code=403, detail="revoked")
        return "owner", "tenant-test", "business-test"
    original = studio.prepare_advertising_creatives
    def preview(**kwargs):
        nonlocal active
        result = original(**kwargs)
        active = False
        return result
    monkeypatch.setattr(routes, "business_owner_scope", authorize)
    monkeypatch.setattr(studio, "prepare_advertising_creatives", preview)
    monkeypatch.setattr(pipeline, "visual_scene_breakdown", lambda *a, **kw: pytest.fail("unaccounted model invoked"))
    router = APIRouter()
    routes.register_business_workspace_commercial_routes(router=router, auth_bundle=object(),
        purchases=object(), scene_agent=object())
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post("/business-workspace/commercial/advertising/creatives/prepare",
            json=dict(campaign_id="campaign-test", headline="Title", description="Description",
                brand_context="Brand", campaign_goal="awareness", kind="image", formats=["square"], use_ai=True))
    assert response.status_code == 403
    assert "creatives" not in response.json()
