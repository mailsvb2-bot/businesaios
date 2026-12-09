from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable, Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

CANON_BOUNDED_REPOSITORY_SOURCE_SCAN = True

_EXCLUDED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "artifacts",
        "build",
        "coverage_html",
        "dist",
        "env",
        "htmlcov",
        "node_modules",
        "runtime_data",
        "site-packages",
        "tmp",
        "venv",
    }
)
_DEFAULT_MAX_SOURCE_BYTES = 4 * 1024 * 1024


def iter_repository_python_files(
    root: Path,
    *,
    excluded_directory_names: Iterable[str] = _EXCLUDED_DIRECTORY_NAMES,
) -> tuple[Path, ...]:
    """Return regular in-tree Python files without following symlinks.

    The iterative scandir traversal avoids the unbounded `Path.rglob` behavior
    that can descend into virtual environments, extracted artifacts, mounted
    runtime data, or symlink cycles during architecture collection.
    """

    resolved_root = root.resolve()
    excluded = frozenset(str(name) for name in excluded_directory_names)
    files: list[Path] = []
    pending = [resolved_root]
    while pending:
        directory = pending.pop()
        try:
            entries = tuple(os.scandir(directory))
        except (FileNotFoundError, NotADirectoryError, PermissionError, OSError):
            continue
        for entry in entries:
            if entry.name in excluded:
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if entry.name.endswith(".py"):
                files.append(Path(entry.path))
    return tuple(sorted(files))


def read_python_source(
    path: Path,
    *,
    max_bytes: int = _DEFAULT_MAX_SOURCE_BYTES,
) -> str:
    """Read one bounded regular Python source file as UTF-8."""

    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"not a regular source file: {path}")
    if info.st_size > max_bytes:
        raise ValueError(
            f"source file exceeds {max_bytes} bytes: {path} ({info.st_size})"
        )
    with path.open("rb") as handle:
        payload = handle.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError(f"source file exceeds {max_bytes} bytes: {path}")
    return payload.decode("utf-8")


def matches_verified_checkout(root: Path, *, base: str, patch: bytes, candidate_status: str) -> bool:
    """Check local candidate binding using the existing bounded CI command owner.

    No commands or arguments are supplied by the caller beyond the checkout root.
    A matching candidate is not proof of a deployed revision.
    """
    from scripts.ci.subprocess_io import run_command

    def git(*args: str):
        return run_command(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
            cwd=root, timeout=5, echo_output=False,
        )

    if candidate_status not in {"verified_candidate", "staged_candidate"}:
        return False
    try:
        top = git("rev-parse", "--show-toplevel")
        head = git("rev-parse", "HEAD")
        status = git("status", "--porcelain", "--untracked-files=all")
        if (top.returncode or head.returncode or status.returncode
                or Path(top.stdout.strip()).resolve() != root.resolve()
                or head.stdout.strip() != base):
            return False
        if candidate_status == "verified_candidate":
            return not status.stdout.strip()
        staged = git("diff", "--no-ext-diff", "--no-textconv", "--cached", "--binary", "HEAD", "--")
        unstaged = git("diff", "--no-ext-diff", "--no-textconv", "--binary", "--")
        return (staged.returncode == unstaged.returncode == 0
                and staged.stdout.encode("utf-8") == patch and not unstaged.stdout
                and not any(line.startswith("??") for line in status.stdout.splitlines()))
    except (OSError, UnicodeError, ValueError):
        return False


def valid_engineering_evidence(evidence: Mapping[str, Any], *, base: str, patch: bytes) -> bool:
    """Validate the same artifact contract for projection and staging."""
    return not (
        evidence.get("schema") != "engineering_repair.v1"
        or evidence.get("status") not in {"verified_candidate", "staged_candidate"}
        or evidence.get("gate") != "full"
        or type(evidence.get("gate_returncode")) is not int
        or evidence["gate_returncode"] != 0
        or evidence.get("applied_to_source") is not (evidence["status"] == "staged_candidate")
        or not re.fullmatch(r"[0-9a-f]{40,64}", base)
        or base != evidence.get("base_sha")
        or not patch.startswith(b"diff --git ")
        or sha256(patch).hexdigest() != evidence.get("patch_sha256")
        or type(evidence.get("before")) is not int
        or type(evidence.get("after")) is not int
        or not 0 <= evidence["after"] < evidence["before"]
    )


__all__ = [
    "CANON_BOUNDED_REPOSITORY_SOURCE_SCAN",
    "iter_repository_python_files",
    "read_python_source",
    "matches_verified_checkout",
    "valid_engineering_evidence",
]
