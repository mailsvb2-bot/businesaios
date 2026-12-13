from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts.ci.repository_sources import iter_repository_python_files

PROJECT_ROOT_PREFIXES = (
    "application",
    "runtime",
    "observability",
    "execution",
    "interfaces",
    "connectors",
    "governance",
    "security",
    "tenancy",
    "storage",
    "config",
    "canon",
    "tools",
    "scripts",
)


@dataclass(frozen=True)
class ImportEdge:
    source: str
    target: str
    context: str = "module"


def _imports(node: ast.AST, context: str = "module"):
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield node, context
        return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and context == "module":
        context = "local"
    if isinstance(node, ast.If) and (
        (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
        or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
    ):
        for child in node.body:
            yield from _imports(child, "TYPE_CHECKING")
        for child in node.orelse:
            yield from _imports(child, context)
        return
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.expr):
            yield from _imports(child, context)


def module_name_from_path(root: Path, file_path: Path) -> str:
    relative = file_path.relative_to(root)
    parts = list(relative.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _matches_include_paths(file_path: Path, root: Path, include_paths: Sequence[str] | None) -> bool:
    if not include_paths:
        return True
    rel = file_path.relative_to(root).as_posix()
    return any(rel == prefix or rel.startswith(prefix.rstrip('/') + '/') for prefix in include_paths)


def collect_python_files(root: Path, include_paths: Sequence[str] | None = None) -> list[Path]:
    return [p for p in iter_repository_python_files(root) if _matches_include_paths(p, root.resolve(), include_paths)]


def parse_imports_for_file(root: Path, file_path: Path) -> list[ImportEdge]:
    source_module = module_name_from_path(root, file_path)
    text = file_path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(file_path))
    edges: list[ImportEdge] = []

    for node, context in _imports(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.append(ImportEdge(source=source_module, target=alias.name, context=context))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = source_module.split(".")
                if file_path.name != "__init__.py":
                    parts = parts[:-1]
                base = parts[: max(0, len(parts) - node.level + 1)]
                target = ".".join(base + (node.module.split(".") if node.module else []))
            else:
                if not node.module:
                    continue
                target = node.module
            if target == "urllib":
                for alias in node.names:
                    edges.append(ImportEdge(source=source_module, target=f"urllib.{alias.name}", context=context))
            elif target:
                edges.append(ImportEdge(source=source_module, target=target, context=context))
    return edges


def build_import_graph(root: Path, include_paths: Sequence[str] | None = None) -> list[ImportEdge]:
    edges: list[ImportEdge] = []
    for file_path in collect_python_files(root, include_paths=include_paths):
        edges.extend(parse_imports_for_file(root, file_path))
    return edges


def _is_internal(name: str) -> bool:
    return any(name == p or name.startswith(p + ".") for p in PROJECT_ROOT_PREFIXES)


def internal_import_edges(edges: Iterable[ImportEdge]) -> list[ImportEdge]:
    return [e for e in edges if _is_internal(e.source) and _is_internal(e.target)]


def detect_cycles(edges: Iterable[ImportEdge]) -> list[tuple[str, ...]]:
    adjacency: dict[str, set[str]] = {}
    for edge in edges:
        adjacency.setdefault(edge.source, set()).add(edge.target)

    visited: set[str] = set()
    active: set[str] = set()
    stack: list[str] = []
    cycles: list[tuple[str, ...]] = []

    def dfs(node: str) -> None:
        visited.add(node)
        active.add(node)
        stack.append(node)
        for nxt in sorted(adjacency.get(node, ())):
            if nxt not in visited:
                dfs(nxt)
            elif nxt in active:
                idx = stack.index(nxt)
                cycles.append(tuple(stack[idx:] + [nxt]))
        active.remove(node)
        stack.pop()

    for node in sorted(adjacency):
        if node not in visited:
            dfs(node)

    result: list[tuple[str, ...]] = []
    seen = set()
    for cycle in cycles:
        if cycle not in seen:
            seen.add(cycle)
            result.append(cycle)
    return result
