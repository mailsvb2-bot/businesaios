"""P2-37: routable owner navigation over the existing workspace components (default OFF)."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _app() -> str:
    return (ROOT / "App.jsx").read_text(encoding="utf-8")


def test_routes_are_the_owner_journey_in_order() -> None:
    app = _app()
    labels = re.findall(r'\{ id: "(\w+)", label: "([^"]+)" \}', app)
    assert labels[:7] == [
        ("home", "Главная"), ("customers", "Клиенты"), ("sales", "Продажи"), ("ai", "ИИ"),
        ("ads", "Реклама"), ("finance", "Финансы"), ("settings", "Настройки"),
    ]


def test_navigation_is_flagged_off_by_default_and_keeps_one_page_otherwise() -> None:
    app = _app()
    assert 'import.meta.env.VITE_BAI_ROUTED_NAVIGATION || ""' in app
    assert '=== "true"' in app
    # Without the flag every group is display: contents (the old single page).
    assert 'display: ROUTED_NAVIGATION && activeRoute !== routeId ? "none" : "contents"' in app
    assert "{ROUTED_NAVIGATION ? <nav" in app


def test_every_existing_workspace_component_is_kept_and_assigned_to_a_route() -> None:
    app = _app()
    for component in ("BusinessDiscoveryPanel", "BusinessIntelligencePanel", "DiscoverBuildMeasurePanel",
                      "EventLandingWorkspace", "BusinessSettingsWorkspace", "OwnerControlWorkspace",
                      "SupportCasesWorkspace", "CommercialSalesWorkspace", "ProgramPublicationWorkspace",
                      "AdvertisingStudioWorkspace", "AcquisitionPlanner"):
        assert f"<{component}" in app, component
    for route in ("home", "customers", "sales", "ai", "ads", "finance", "settings"):
        assert f'data-route="{route}" style={{routeStyle("{route}")}}' in app, route


def test_section_links_switch_route_instead_of_scrolling_a_hidden_page() -> None:
    app = _app()
    # Only revealSection itself scrolls; every other call site goes through it.
    assert app.count("scrollIntoView") == 1
    assert "const openWorkspaceSection = (sectionId) => revealSection(sectionId);" in app
    assert '"business-operations-title": "sales"' in app
    assert '"connections-panel": "settings"' in app
