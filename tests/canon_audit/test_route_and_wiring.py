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


def test_contract_calls_do_not_hide_execution(tmp_path: Path) -> None:
    caller = "interfaces.messaging._shared.send_guard:guarded_send"
    lock = "runtime.execution.messaging_execution_path_lock:"
    guard = CallEdge(caller, lock + "assert_messaging_execution_entrypoint", tmp_path, 1)
    direct = CallEdge(caller, lock + "execute", tmp_path, 2)
    other = CallEdge("interfaces.x:send", guard.callee_ref, tmp_path, 3)
    for scan in (scan_route_expectations, scan_entrypoint_runtime_shortcuts):
        assert not scan([guard])
        assert len(scan([guard, direct, other])) == 2


def test_relative_root_and_collection_annotation(tmp_path: Path, monkeypatch) -> None:
    from tools.canon_audit.checks import run_canon_checks

    monkeypatch.chdir(tmp_path)
    (tmp_path / "sample.py").write_text(
        "from collections.abc import Container\n"
        "def lookup(ids: Container[str], container):\n"
        "    return container['executor']\n", encoding="utf-8",
    )
    report = run_canon_checks(Path("."))
    assert [v.subject for v in report.violations if v.code == "CANON_DI_CONTAINER"] == ["sample"]
    (tmp_path / "sample.py").write_text(
        "from collections.abc import Container\ndef check(ids: Container[str]):\n    return 'a' in ids\n",
        encoding="utf-8",
    )
    assert not any(v.code == "CANON_DI_CONTAINER" for v in run_canon_checks(Path(".")).violations)


def test_cycle_keeps_runtime_local_and_typing_edges(tmp_path: Path) -> None:
    from tools.canon_audit.checks import check_import_cycles
    from tools.canon_audit.import_graph import build_import_graph

    package = tmp_path / "runtime"
    package.mkdir()
    (package / "a.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import runtime.b\n"
        "else:\n    import runtime.c\n", encoding="utf-8",
    )
    (package / "b.py").write_text("async def f():\n    import runtime.a\n", encoding="utf-8")
    (package / "c.py").write_text("import runtime.a\n", encoding="utf-8")
    edges = build_import_graph(tmp_path)
    findings = check_import_cycles(edges)
    assert findings == check_import_cycles(reversed(edges))
    assert len(findings) == 2
    assert "TYPE_CHECKING, local" in findings[0].message
    assert "module, module" in findings[1].message


def test_effect_owner_boundary_is_a_module_boundary(tmp_path: Path) -> None:
    from tools.canon_audit.owner_misuse_scan import scan_owner_misuse
    from tools.canon_audit.registry import ManifestRegistry

    callers = ["runtime._internal.transport", "runtime.execution", "runtime.execution_shadow", "runtime._internal2"]
    calls = [CallEdge(f"{name}:run", "runtime._internal.client:send", tmp_path, 1) for name in callers]
    findings = scan_owner_misuse(calls, ManifestRegistry.from_default_manifests())
    assert [v.subject for v in findings] == callers[2:]


def test_effect_literals_ignore_comments_and_match_real_values(tmp_path: Path) -> None:
    from tools.canon_audit.effect_seal_scan import scan_effect_literals_outside_seal

    path = tmp_path / "demo.py"
    path.write_text("# authorization\ndef get_token(token): return token\n", encoding="utf-8")
    assert not scan_effect_literals_outside_seal(tmp_path)
    for value in ("b'Authorization'", "f'https://{host}'", "'to' 'ken'"):
        path.write_text(f"data = {value}\n", encoding="utf-8")
        assert scan_effect_literals_outside_seal(tmp_path)[0].code == "CANON_EFFECT_LITERAL_OUTSIDE_SEAL"


def test_factory_name_evidence_keeps_all_candidates(tmp_path: Path) -> None:
    from tools.canon_audit.factory_resolution import scan_factory_resolution_risks

    edges = [ConstructorEdge("example", "builder", ref, None, tmp_path, 1)
             for ref in ("provider:Factory", "provider:parse", "utils:parse")]
    findings = scan_factory_resolution_risks(edges)
    assert [v.match_basis for v in findings] == ["symbol", "module", "caller_scope"]
    assert all(v.code == "CANON_FACTORY_RESOLUTION_RISK" for v in findings)


def test_sealed_effects_distinguish_url_parsing_from_network(tmp_path: Path) -> None:
    from tools.canon_audit.checks import check_sealed_effects
    from tools.canon_audit.import_graph import build_import_graph

    path = tmp_path / "consumer.py"
    path.write_text(
        "import urllib.parse\n"
        "from urllib.parse import urlsplit\n"
        "from urllib import parse as parser\n"
        "from urllib import parse, request as network\n"
        "import urllib.request\n"
        "from urllib.request import urlopen\n"
        "import urllib\n"
        "from urllib import *\n"
        "import socket\n", encoding="utf-8",
    )
    edges = build_import_graph(tmp_path)
    findings = check_sealed_effects(edges)
    assert len(findings) == 6
    assert all("urllib.parse" not in item.message for item in findings)
    assert sum("urllib.request" in item.message for item in findings) == 3
    assert any("'urllib.*'" in item.message for item in findings)
