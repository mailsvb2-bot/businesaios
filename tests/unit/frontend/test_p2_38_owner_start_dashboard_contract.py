"""P2-38: owner start dashboard from facts the workspace already proves (default OFF)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_dashboard_shows_the_six_owner_facts() -> None:
    panel = _read("BusinessIntelligencePanel.jsx")
    for label in ("Новые обращения", "Продажи", "Расходы", "Ждут подтверждения", "Ошибки каналов", "Следующее действие"):
        assert f">{label}<" in panel, label


def test_dashboard_never_invents_numbers_or_executes() -> None:
    panel = _read("BusinessIntelligencePanel.jsx")
    start = panel.index("export function OwnerStartDashboard")
    body = panel[start:]
    assert 'meta.revenue_money_status === "verified_minor_units"' in body  # amount only under strict contract
    assert '"—"' in body  # unknown is shown as unknown, never as zero
    assert "рекламный расход без подтверждённого источника не показываем" in body
    assert all(token not in body for token in ("fetch(", "/actions/execute", "postJson", "dispatch("))


def test_app_wires_dashboard_behind_flag_on_home_route() -> None:
    app = _read("App.jsx")
    assert "VITE_BAI_OWNER_START_DASHBOARD" in app
    assert "{OWNER_START_DASHBOARD ? <OwnerStartDashboard" in app
    home = app.index('data-route="home"')
    assert app.index("<OwnerStartDashboard") > home
    assert "`${baseApi}/business-workspace/ai-budget`" in app  # P1-32 single budget owner view
    assert "inquiries={communications ? communications.counts.inbound : null}" in app
