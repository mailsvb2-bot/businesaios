from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from pathlib import Path

from tools.canon_audit.contracts import ArchitectureViolation
from tools.canon_audit.import_graph import collect_python_files, module_name_from_path

# A domain registry, data dictionary, comment or test name is not a service locator.
LOCATOR_NAMES = {"container", "servicecontainer", "dicontainer", "servicelocator", "injector"}
LOOKUPS = {"get", "require", "resolve", "get_service", "get_instance", "provide"}
REGISTRATION = {"register", "bind", "provide", "add_service"}


def _locator_name(name: str) -> bool:
    return re.sub(r"[^a-z]", "", name.lower()) in LOCATOR_NAMES


def _receiver_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _generic_annotations(tree: ast.AST) -> set[ast.Subscript]:
    # Only imported ABC subscriptions in type positions. Runtime indexing remains evidence.
    names = {
        alias.asname or alias.name
        for stmt in getattr(tree, "body", ())
        if isinstance(stmt, ast.ImportFrom) and stmt.module in {"collections.abc", "typing"}
        for alias in stmt.names if alias.name == "Container"
    }
    if not names:
        return set()
    return {
        item for node in ast.walk(tree)
        for annotation in (getattr(node, "annotation", None), getattr(node, "returns", None))
        if annotation is not None
        for item in ast.walk(annotation)
        if isinstance(item, ast.Subscript) and isinstance(item.value, ast.Name)
        and item.value.id in names and isinstance(item.slice, (ast.Name, ast.Attribute))
    }


def _evidence(tree: ast.AST) -> set[tuple[int, str]]:
    generics = _generic_annotations(tree)
    evidence: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            methods = {item.name for item in node.body if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)}
            if methods & LOOKUPS and methods & REGISTRATION and _locator_name(node.name):
                evidence.add((node.lineno, "service binding and lookup owner"))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in LOOKUPS and _locator_name(_receiver_name(node.func.value)):
                evidence.add((node.lineno, "service locator lookup"))
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            if node not in generics and _locator_name(_receiver_name(node.value)):
                evidence.add((node.lineno, "service locator indexed lookup"))
    return evidence


def scan_di_container_antipatterns(root: Path, include_paths: Sequence[str] | None = None) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    for file_path in collect_python_files(root, include_paths=include_paths):
        module_name = module_name_from_path(root, file_path)
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for _, reason in sorted(_evidence(tree)):
            violations.append(ArchitectureViolation("CANON_DI_CONTAINER", reason, module_name))
    return violations
