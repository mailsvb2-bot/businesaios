from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from tools.canon_audit.contracts import ArchitectureViolation
from tools.canon_audit.import_graph import collect_python_files, module_name_from_path


@dataclass(frozen=True)
class FileScanResult:
    module_name: str
    file_path: Path
    text: str
    tree: ast.AST


def iter_project_files(root: Path, include_paths: Sequence[str] | None = None) -> Iterable[FileScanResult]:
    for file_path in collect_python_files(root, include_paths=include_paths):
        text = file_path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(file_path))
        yield FileScanResult(module_name_from_path(root, file_path), file_path, text, tree)


def scan_dynamic_export_magic(
    root: Path, include_paths: Sequence[str] | None = None
) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    for item in iter_project_files(root, include_paths=include_paths):
        if any(isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "__getattr__" for node in item.tree.body):
            violations.append(
                ArchitectureViolation(
                    "CANON_DYNAMIC_EXPORT_MAGIC",
                    "Package/module-level __getattr__ detected.",
                    item.module_name,
                )
            )
        if any(isinstance(node, ast.Attribute) and node.attr == "modules"
               and isinstance(node.value, ast.Name) and node.value.id == "sys"
               and isinstance(node.ctx, ast.Store | ast.Del) for node in ast.walk(item.tree)) or any(
                   isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store | ast.Del)
                   and isinstance(node.value, ast.Attribute) and node.value.attr == "modules"
                   and isinstance(node.value.value, ast.Name) and node.value.value.id == "sys"
                   for node in ast.walk(item.tree)
               ):
            violations.append(
                ArchitectureViolation(
                    "CANON_DYNAMIC_EXPORT_MAGIC",
                    "sys.modules mutation detected.",
                    item.module_name,
                )
            )
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "import_module" and isinstance(node.func.value, ast.Name)
               and node.func.value.id == "importlib" for node in ast.walk(item.tree)):
            violations.append(
                ArchitectureViolation(
                    "CANON_DYNAMIC_EXPORT_MAGIC",
                    "Dynamic importlib.import_module detected.",
                    item.module_name,
                )
            )
    return violations


def scan_god_modules(
    root: Path,
    max_loc: int = 500,
    max_functions: int = 25,
    max_classes: int = 10,
    include_paths: Sequence[str] | None = None,
) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    for item in iter_project_files(root, include_paths=include_paths):
        loc = len(item.text.splitlines())
        func_count = sum(
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) for node in ast.walk(item.tree)
        )
        class_count = sum(isinstance(node, ast.ClassDef) for node in ast.walk(item.tree))
        if loc > max_loc or func_count > max_functions or class_count > max_classes:
            violations.append(
                ArchitectureViolation(
                    "CANON_GOD_MODULE",
                    f"Potential god-module: loc={loc}, functions={func_count}, classes={class_count}",
                    item.module_name,
                )
            )
    return violations
