"""P2-50/P3-50: ClientPlatform is the public brand; canonical internal owner identities keep BusinessAIOS."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "frontend" / "src"
BRAND = 'const PUBLIC_BRAND = "ClientPlatform";'


def test_public_brand_exposed_by_all_owner_surfaces():
    names = ("App", "AcquisitionPlanner", "BusinessDiscoveryPanel", "BusinessIntelligencePanel",
             "CommercialSalesWorkspace", "DiscoverBuildMeasurePanel", "EventLandingWorkspace",
             "ProgramPublicationWorkspace", "PublicEventLanding", "SupportCasesWorkspace",
             "SupportOperatorConsole")
    for name in names:
        source = (ROOT / (name + ".jsx")).read_text(encoding="utf-8")
        assert BRAND in source, name
        assert "VITE_BAI_PUBLIC_BRAND_CLIENTPLATFORM" not in source, name


def test_brand_mark_and_browser_tab_are_clientplatform():
    app = (ROOT / "App.jsx").read_text(encoding="utf-8")
    assert app.count('<span className="brand-mark">{PUBLIC_BRAND[0]}</span>') == 3
    assert "<title>ClientPlatform</title>" in (ROOT.parent / "index.html").read_text(encoding="utf-8")
    assert "VITE_BAI_PUBLIC_BRAND_CLIENTPLATFORM" not in (ROOT / "main.jsx").read_text(encoding="utf-8")
    assert "ClientPlatform" in (Path(__file__).resolve().parents[3] / "core" / "ux" / "unified_messenger_menu.py").read_text(encoding="utf-8")
