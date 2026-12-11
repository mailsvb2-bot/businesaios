from __future__ import annotations

from pathlib import Path

from tools.canon_audit.call_graph import CallEdge
from tools.canon_audit.constructor_flow import ConstructorEdge
from tools.canon_audit.entrypoint_shortcut_scan import scan_entrypoint_runtime_shortcuts
from tools.canon_audit.provider_wiring_audit import scan_provider_wiring
from tools.canon_audit.route_resolver import scan_route_expectations


def test_entrypoint_runtime_shortcut_flagged() -> None:
    edges = [
        CallEdge(
            caller_fqname="interfaces.api.routes:execute",
            callee_ref="runtime.execution:RuntimeExecutor",
            file_path=Path("dummy.py"),
            lineno=20,
        )
    ]
    assert any(v.code == "CANON_ENTRYPOINT_RUNTIME_SHORTCUT" for v in scan_entrypoint_runtime_shortcuts(edges))
    assert any(v.code == "CANON_ROUTE_FORBIDDEN_CALL" for v in scan_route_expectations(edges))


def test_provider_wiring_forbidden() -> None:
    edges = [
        ConstructorEdge(
            caller_module="application.decision.service",
            caller_scope="DecisionService.__init__",
            target_ref="runtime._internal:EffectRouter",
            assigned_name="router",
            file_path=Path("dummy.py"),
            lineno=8,
        )
    ]
    assert any(v.code == "CANON_PROVIDER_WIRING_DECISION_RUNTIME" for v in scan_provider_wiring(edges))


def test_di_scanner_distinguishes_data_from_service_lookup(tmp_path: Path) -> None:
    from tools.canon_audit.di_container_scan import scan_di_container_antipatterns

    (tmp_path / "ordinary.py").write_text(
        "def test_registry():\n    registry = {'a': 1, 'b': 2, 'c': 3}\n    assert registry.get('a') == 1\n",
        encoding="utf-8",
    )
    (tmp_path / "bypass.py").write_text(
        "def execute(container):\n    return container.resolve('executor')\n", encoding="utf-8",
    )
    result = scan_di_container_antipatterns(tmp_path)
    assert [(item.code, item.subject) for item in result] == [("CANON_DI_CONTAINER", "bypass")]


def test_di_scanner_detects_locator_definition_and_index(tmp_path: Path) -> None:
    from tools.canon_audit.di_container_scan import scan_di_container_antipatterns

    (tmp_path / "locator.py").write_text(
        "class ServiceLocator:\n    def bind(self, name, value):\n        self.services[name] = value\n"
        "    def resolve(self, name):\n        return self.services[name]\n"
        "def execute(container):\n    return container['executor']\n", encoding="utf-8",
    )
    assert len(scan_di_container_antipatterns(tmp_path)) == 2


def test_shared_flow_resolves_local_alias(tmp_path: Path) -> None:
    from tools.canon_audit.call_graph import build_call_graph
    from tools.canon_audit.constructor_flow import build_constructor_flow

    (tmp_path / "example.py").write_text(
        "from runtime.execution import RuntimeExecutor\ndef run():\n    factory = RuntimeExecutor\n    executor = factory()\n", encoding="utf-8",
    )
    assert any(edge.callee_ref == "runtime.execution:RuntimeExecutor" for edge in build_call_graph(tmp_path))
    assert any(edge.target_ref == "runtime.execution:RuntimeExecutor" for edge in build_constructor_flow(tmp_path))


def test_dynamic_export_scan_ignores_strings(tmp_path: Path) -> None:
    from tools.canon_audit.scanners import scan_dynamic_export_magic

    (tmp_path / "sample.py").write_text('text = "sys.modules importlib.import_module __getattr__("\n', encoding="utf-8")
    assert scan_dynamic_export_magic(tmp_path) == []
    (tmp_path / "sample.py").write_text('import sys\nsys.modules["alias"] = object()\n', encoding="utf-8")
    assert len(scan_dynamic_export_magic(tmp_path)) == 1
