"""P2-46: read-only creative library over visual_creatives + creative_trials/creative_winner."""
from __future__ import annotations

from pathlib import Path

from application.business_flows import creative_trials as ct
from application.business_flows import creative_winner as cw
from application.business_flows import visual_creatives as vc

ROOT = Path(__file__).resolve().parents[3]


def test_library_lists_visuals_without_paths_and_trials_with_preview_only():
    brief = vc.build_brief("Вебинар")
    visual = vc.generated_fact(brief, path="/srv/private/v.png", size=1024)
    arms = "v1:job1:5000:40:12:3;v2:job2:5000:40:4:1"
    trial = ct.record("2026-11-01|2026-11-14|" + arms, now_ms=1)
    view = cw.library(visual_facts=[visual, dict(visual)], trial_facts=[trial])
    assert len(view["visuals"]) == 1 and view["visuals"][0]["status"] == "generated"
    assert "/srv/private" not in str(view)  # local media paths never leave the server
    (row,) = view["trials"]
    expected = cw.preview(ct.replay([trial])[trial["trial_id"]])
    assert row["fingerprint"] == expected["fingerprint"] and row["status"] == expected["recommendation"]["status"]
    assert row["applied_winner"] is None and view["spend_authorized"] is False and view["apply_requires_review"] is True


def test_applied_winner_and_broken_trials_are_reported_honestly():
    trial = ct.record("2026-11-01|2026-11-14|v1:job1:5000:60:30:3;v2:job2:5000:60:5:1", now_ms=1)
    state = ct.replay([trial])[trial["trial_id"]]
    pv = cw.preview(state)
    assert pv["recommendation"]["status"] == "ready"
    plan = cw.apply(state, expected_revision=1, expected_fingerprint=pv["fingerprint"], confirmed=True)
    facts = [trial, ct.applied(plan, state, now_ms=2)]
    broken = {"step": "trial_recorded", "trial_id": "bad-1", "trial": {"revision": 1}, "at_ms": 3}
    view = cw.library(visual_facts=[], trial_facts=facts + [broken])
    by_id = {t["trial_id"]: t for t in view["trials"]}
    assert by_id["bad-1"]["status"] == "invalid_evidence"
    assert by_id[trial["trial_id"]]["applied_winner"] == plan["winner_variant_id"]


def test_route_and_ui_are_flagged_and_read_only():
    route = (ROOT / "adapters/api/fastapi/business_workspace_commercial_routes.py").read_text(encoding="utf-8")
    assert '"BAI_AD_CREATIVE_LIBRARY_ENABLED", False' in route and "creatives/library" in route
    ui = (ROOT / "frontend/src/AdvertisingStudioWorkspace.jsx").read_text(encoding="utf-8")
    assert 'VITE_BAI_AD_CREATIVE_LIBRARY === "true"' in ui and "postJson(" in ui
    assert ui.count("postJson(") == 1  # the library adds no write call
