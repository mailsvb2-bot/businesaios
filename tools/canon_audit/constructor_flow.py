from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.canon_audit.call_graph import collect_flows


@dataclass(frozen=True)
class ConstructorEdge:
    caller_module: str
    caller_scope: str
    target_ref: str
    assigned_name: str | None
    file_path: Path
    lineno: int


def project_constructor_edges(collectors) -> list[ConstructorEdge]:
    return [
        ConstructorEdge(collector.module_name, scope, target, name, collector.file_path, lineno)
        for collector in collectors
        for scope, target, name, lineno in collector.assignments
    ]


def build_constructor_flow(root: Path, include_paths: Sequence[str] | None = None) -> list[ConstructorEdge]:
    return project_constructor_edges(collect_flows(root, include_paths))
