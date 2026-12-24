"""Standalone servers own provider I/O. They share nothing with the application but an HTTP contract."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVERS = sorted(p.name for p in (ROOT / "gateways").iterdir() if (p / "Dockerfile").is_file())
PACKAGES = {p.name for p in ROOT.iterdir() if p.is_dir() and any(p.glob("*.py"))} | {"gateways"}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


def _tracked() -> list[str]:
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.py"], cwd=ROOT, check=True, capture_output=True, text=True)
    return [f for f in listed.stdout.split() if (ROOT / f).is_file()]


def test_application_never_imports_a_server() -> None:
    offenders = [f for f in _tracked() if not f.startswith(("gateways/", "tests/"))
                 and any(m.split(".")[0] == "gateways" for m in _imports(ROOT / f))]
    assert SERVERS == ["ucr_sidecar", "visual_provider", "visual_render"] and offenders == []


def test_server_imports_only_itself() -> None:
    offenders = [(f, m) for f in _tracked() if f.startswith("gateways/") for m in _imports(ROOT / f)
                 if m.split(".")[0] in PACKAGES and not m.startswith("gateways." + f.split("/")[1])]
    assert offenders == []


def test_servers_hold_no_decision_or_event_ownership() -> None:
    for path in (ROOT / "gateways").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "DecisionCore" not in text and "event_store" not in text, path


def test_image_copies_only_its_own_server_and_keys_stay_out_of_images() -> None:
    for name in SERVERS:
        lines = (ROOT / "gateways" / name / "Dockerfile").read_text(encoding="utf-8").splitlines()
        sources = [line.split()[1] for line in lines if line.startswith("COPY ") and "--from" not in line]
        assert sources and all(s.startswith(f"gateways/{name}") for s in sources)
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "**/*.env" in ignored and "deploy/gateway-secrets" in ignored
    assert "deploy/gateways.env" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_compose_publishes_servers_on_loopback_and_only_by_profile() -> None:
    import yaml

    services = yaml.safe_load((ROOT / "deploy" / "gateways.compose.yml").read_text(encoding="utf-8"))["services"]
    assert set(services) == {"visual-provider", "visual-render", "ucr-bridge"}
    for service in services.values():
        assert service["profiles"] and service["read_only"] is True and service["cap_drop"] == ["ALL"]
        assert all(str(port).startswith("127.0.0.1:") for port in service.get("ports", ()))


def test_ucr_client_and_bridge_agree_on_the_wire_contract() -> None:
    from gateways.ucr_sidecar.server import UCR_PINNED_REVISION
    from interfaces.ucr import gateway

    header = "X-BusinesAIOS-UCR-Revision"
    assert gateway.UCR_PINNED_REVISION == UCR_PINNED_REVISION
    assert header in Path(gateway.__file__).read_text(encoding="utf-8")
    assert header in (ROOT / "gateways" / "ucr_sidecar" / "server.py").read_text(encoding="utf-8")
