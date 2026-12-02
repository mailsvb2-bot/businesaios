"""P2-39: next steps open the canonical workflow with its readiness state, not a bare scrollIntoView."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_next_step_declares_its_canonical_route_and_requirement() -> None:
    model = _read("intelligenceNextSteps.js")
    assert model.count("workflow: Object.freeze({ route:") == 6
    assert "scrollIntoView" not in model and "fetch(" not in model and "/actions/execute" not in model


def test_panel_and_app_hand_off_with_readiness() -> None:
    panel = _read("BusinessIntelligencePanel.jsx")
    app = _read("App.jsx")
    assert "openNextStepWorkflow(step, readinessFacts || {}, onOpenWorkflow)" in panel
    assert "nextStepReadiness(step, readinessFacts || {}).label" in panel
    assert "onOpenWorkflow={NEXT_STEP_WORKFLOW ? openWorkflow : undefined}" in app and "VITE_BAI_NEXT_STEP_WORKFLOW" in app and "readinessFacts={readinessFacts}" in app
    assert "Открыт сценарий:" in app and "revealSection(handoff.surfaceId)" in app
    assert "crmReady: Boolean(salesSources?.canonical_source || hubspotCanRefreshSales)" in app


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_readiness_states_follow_proven_facts() -> None:
    script = (
        f"import {{ buildIntelligenceNextSteps, nextStepReadiness, openNextStepWorkflow }} from {json.dumps((ROOT / 'intelligenceNextSteps.js').as_uri())};"
        "const steps = buildIntelligenceNextSteps(['low_retention','low_revenue_signal','low_offer_ctr','high_blocked_decision_ratio']);"
        "const byReason = Object.fromEntries(steps.map((s) => [s.reason, s]));"
        "const out = {"
        " none: nextStepReadiness(byReason.low_retention, {}).state,"
        " noSend: nextStepReadiness(byReason.low_retention, { readConfirmed: true }).state,"
        " send: nextStepReadiness(byReason.low_retention, { readConfirmed: true, sendReady: true }).state,"
        " noCrm: nextStepReadiness(byReason.low_revenue_signal, { readConfirmed: true }).state,"
        " ads: nextStepReadiness(byReason.low_offer_ctr, { readConfirmed: true, sendReady: true, crmReady: true }).state,"
        " handoff: null };"
        "openNextStepWorkflow(byReason.low_retention, {}, (h) => { out.handoff = h; });"
        "console.log(JSON.stringify(out));"
    )
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60, check=True)
    out = json.loads(result.stdout)
    assert out["none"] == "needs_connection"
    assert out["noSend"] == "needs_send_path"
    assert out["send"] == "ready"
    assert out["noCrm"] == "needs_crm"
    assert out["ads"] == "analysis_only"  # the acquisition planner never launches spend
    assert out["handoff"]["route"] == "customers" and out["handoff"]["surfaceId"] == "business-customers-title"
