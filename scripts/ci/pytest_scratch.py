"""Exactly owned CI pytest scratch, finalized after the worker has exited."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

ROOT_ENV = "BAI_CI_PYTEST_SCRATCH_ROOT"
PID_ENV = "BAI_CI_PYTEST_SCRATCH_PID"
_PREFIXES = ("bai-test-data-", "bai-hypothesis-", "bai-pytest-run-", "bai-pytest-bin-")
_MANIFEST = "owned.jsonl"


def begin_worker() -> None:
    if ROOT_ENV in os.environ and not os.environ.get(PID_ENV):
        os.environ[PID_ENV] = str(os.getpid())


def worker_root() -> Path | None:
    if not os.environ.get(ROOT_ENV) or os.environ.get(PID_ENV) != str(os.getpid()):
        return None
    root = Path(os.environ[ROOT_ENV])
    if not root.is_absolute() or root.is_symlink() or root.resolve() != root or not root.is_dir():
        raise OSError("invalid managed pytest scratch root")
    return root


def record_worker_path(directory: Path, identity: tuple[int, int]) -> None:
    root = worker_root()
    if root is None or directory.parent != root or not directory.name.startswith(_PREFIXES):
        raise OSError("invalid managed pytest scratch allocation")
    with (root / _MANIFEST).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps([directory.name, *identity]) + "\n")


def create_parent_root() -> tuple[Path, tuple[int, int]]:
    runner = os.environ.get("RUNNER_TEMP") if os.environ.get("GITHUB_ACTIONS") == "true" else None
    root = Path(tempfile.mkdtemp(prefix="bai-pytest-owned-", dir=runner if runner and Path(runner).is_dir() else None)).resolve()
    info = root.lstat()
    return root, (info.st_dev, info.st_ino)


def cleanup_parent_root(root: Path, identity: tuple[int, int]) -> None:
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
        raise OSError("managed pytest scratch root identity changed")
    manifest = root / _MANIFEST
    if manifest.is_symlink():
        raise OSError("managed pytest scratch manifest identity changed")
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()] if manifest.exists() else []
    errors = []
    for name, dev, ino in reversed(rows):
        if not isinstance(name, str) or Path(name).name != name or not name.startswith(_PREFIXES):
            raise OSError("invalid managed pytest scratch manifest entry")
        path = root / name
        try:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (dev, ino):
                raise OSError(f"owned pytest scratch identity changed: {path}")
            shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append(str(exc))
    if errors:
        raise OSError("; ".join(errors))
    if manifest.exists():
        manifest.unlink()
    root.rmdir()  # Never recursively remove an unrecorded or replaced allocation.
