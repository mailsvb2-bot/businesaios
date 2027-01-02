from __future__ import annotations

import atexit
import os
import shutil
import stat
import sys
import tempfile
import textwrap
from functools import partial
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

# Repository test runs disable third-party plugin autoload for hermeticity.
# Load only the required async plugin in that mode. With normal autoload enabled,
# leave registration to pytest so the plugin is not registered twice.
pytest_plugins = (
    ("pytest_asyncio.plugin",)
    if os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") == "1"
    else ()
)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Tests may run on a server whose shell exports APP_ENV=prod. Keep production
# sqlite fallback fail-closed for real runtime processes, but mark pytest as an
# explicit test-local process so unit storage tests can exercise sqlite contracts.
os.environ["BUSINESAIOS_TEST_RUN"] = "1"
os.environ["BUSINESAIOS_TESTS_CONFTEST_LOADED"] = "1"
os.environ["BUSINESAIOS_ALLOW_TEST_SQLITE_FALLBACK"] = "1"

def _remove_owned_temp_dir(directory: str, owner_pid: int, identity: tuple[int, int]) -> None:
    # A forked child can inherit callbacks but must never remove its parent's
    # test data. Remove only the directory this process actually created.
    if os.getpid() == owner_pid:
        try:
            info = Path(directory).lstat()
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
                raise OSError(f"owned pytest scratch identity changed: {directory}")
            shutil.rmtree(directory)
        except FileNotFoundError:
            pass


def _owned_temp_dir(prefix: str, *, parent: Path | None = None) -> str:
    # On a hosted/self-hosted Actions runner, job-owned temp storage also
    # allows the job lifecycle to clean up after abrupt process termination.
    runner_temp = os.environ.get("RUNNER_TEMP") if os.environ.get("GITHUB_ACTIONS") == "true" else None
    from scripts.ci.pytest_scratch import record_worker_path, worker_root
    from scripts.ci.subprocess_io import register_owned_pytest_scratch

    managed = worker_root()
    directory = tempfile.mkdtemp(prefix=prefix, dir=managed or parent or (runner_temp if runner_temp and Path(runner_temp).is_dir() else None))
    info = Path(directory).lstat()
    if managed is not None:
        record_worker_path(Path(directory), (info.st_dev, info.st_ino))
        return directory  # Parent cleans only after worker handles are released.
    cleanup = partial(_remove_owned_temp_dir, directory, os.getpid(), (info.st_dev, info.st_ino))
    atexit.register(cleanup)
    register_owned_pytest_scratch(cleanup)
    return directory


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Own default CI tmp_path scratch; never adopt caller-supplied basetemp."""
    if (os.environ.get("GITHUB_ACTIONS") != "true" or
            config.option.basetemp or config.option.collectonly):
        return
    root = Path(_owned_temp_dir("bai-pytest-run-"))
    # pytest owns the child: it may create/reset it without taking ownership of
    # the caller's RUNNER_TEMP or any concurrently running process.
    config.option.basetemp = str(root / "pytest")


# Keep the process-owned directory through plugin teardown and child processes.
# Honor explicitly supplied DATA_DIR without allocating or owning that path.
if "DATA_DIR" not in os.environ:
    os.environ["DATA_DIR"] = _owned_temp_dir("bai-test-data-")
try:
    from hypothesis import settings as _hyp_settings
    from hypothesis.database import DirectoryBasedExampleDatabase as _HypDB

    _hyp_settings.register_profile(
        "hermetic", database=_HypDB(_owned_temp_dir("bai-hypothesis-"))
    )
    _hyp_settings.load_profile("hermetic")
except ImportError:  # pragma: no cover - hypothesis is optional
    pass

_RELEASE_INTEGRITY_TESTS = {
    "tests/test_release_clean.py",
    "tests/arch/test_archive_hygiene_runtime_artifacts_excluded.py",
    "tests/test_release_gate.py",
    "tests/lock/test_super_locks_no_zip_sqlite.py",
    "tests/test_canon_package_v21.py",
}


@pytest.fixture(autouse=True)
def _isolate_decision_core_singleton():
    """Keep pytest cases isolated without weakening same-test singleton law."""

    from core.ai import _reset_decision_core_singleton_for_tests

    _reset_decision_core_singleton_for_tests()
    try:
        yield
    finally:
        _reset_decision_core_singleton_for_tests()


@pytest.fixture(autouse=True)
def _isolate_process_global_safety_runtime(monkeypatch):
    """Prevent one test's breaker/budget state from poisoning another test."""

    from bootstrap.safety_control_boot import build_safety_control_runtime

    monkeypatch.setenv("BUSINESAIOS_SAFETY_PERSISTENT", "0")
    build_safety_control_runtime.cache_clear()
    try:
        yield
    finally:
        build_safety_control_runtime.cache_clear()


def _pytest_bin_dir() -> Path:
    explicit = os.getenv("BUSINESAIOS_PYTEST_BIN_DIR")
    parent = Path(explicit) if explicit else None
    if parent is not None:
        parent.mkdir(parents=True, exist_ok=True)
    # Always allocate only this process's wrappers, even for local concurrent
    # pytest runs. Treat any explicitly supplied directory as caller-owned parent.
    return Path(_owned_temp_dir("bai-pytest-bin-", parent=parent))


def _install_hermetic_python_wrappers() -> None:
    """Ensure pytest-spawned `python` children do not import host sitecustomize."""

    pytest_bin_dir = _pytest_bin_dir()
    pytest_bin_dir.mkdir(parents=True, exist_ok=True)
    site_paths = [p for p in sys.path if p and "site-packages" in p]
    pythonpath = os.pathsep.join([str(ROOT), *site_paths])
    target = str(Path(sys.executable).resolve())
    wrapper = textwrap.dedent(
        f"""\
        #!/usr/bin/env sh
        export PYTHONDONTWRITEBYTECODE=1
        if [ -n "$PYTHONPATH" ]; then
          export PYTHONPATH="{pythonpath}:$PYTHONPATH"
        else
          export PYTHONPATH="{pythonpath}"
        fi
        exec "{target}" -S "$@"
        """
    )
    for name in ("python", "python3"):
        path = pytest_bin_dir / name
        path.write_text(wrapper, encoding="utf-8")
        path.chmod(0o755)
    current_path = os.environ.get("PATH", "")
    prefix = str(pytest_bin_dir)
    if not current_path.startswith(prefix + os.pathsep):
        os.environ["PATH"] = prefix + os.pathsep + current_path


def _unlink_matching_files(
    base: Path,
    patterns: tuple[str, ...],
) -> None:
    if not base.exists():
        return
    for pattern in patterns:
        for path in base.glob(pattern):
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink()
            except FileNotFoundError:
                pass


def _remove_runtime_artifacts() -> None:
    transient_dirs = (
        ROOT / ".runtime",
        ROOT / ".pytest_cache",
        ROOT / "tests" / "__pycache__",
        ROOT / "runtime" / "data" / "demo" / ".runtime",
    )
    for transient in transient_dirs:
        if transient.is_dir():
            shutil.rmtree(transient, ignore_errors=True)

    _unlink_matching_files(
        ROOT / "runtime" / "data" / "demo",
        ("*.db", "*.db-shm", "*.db-wal"),
    )
    _unlink_matching_files(
        ROOT / "runtime" / "entrypoints" / "data",
        ("*.db", "*.db-shm", "*.db-wal", "*.sqlite", "*.sqlite-shm", "*.sqlite-wal", "*.sqlite3", "*.sqlite3-shm", "*.sqlite3-wal"),
    )
    _unlink_matching_files(
        ROOT / "runtime" / "data" / "security",
        ("*.jsonl",),
    )
    _unlink_matching_files(ROOT / "security", ("*.jsonl",))
    _unlink_matching_files(ROOT, ("wave*_*.txt",))

    # Runtime stores must never leak into the source tree. Release-integrity
    # tests request this cleanup explicitly before checking repository hygiene.
    mutable_data_root = ROOT / "data"
    if mutable_data_root.exists():
        for pattern in ("*.sqlite", "*.sqlite3", "*.db", "*.sqlite-wal", "*.sqlite-shm", "*.sqlite3-wal", "*.sqlite3-shm", "*.db-wal", "*.db-shm"):
            for path in mutable_data_root.rglob(pattern):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

    if os.environ.get("BUSINESAIOS_DEEP_TEST_CLEANUP", "").strip() == "1":
        for path in ROOT.rglob("__pycache__"):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
        for path in ROOT.rglob("*.pyc"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass


def pytest_sessionstart(session) -> None:  # type: ignore[no-untyped-def]
    _install_hermetic_python_wrappers()
    _remove_runtime_artifacts()


def pytest_collection_finish(session) -> None:  # type: ignore[no-untyped-def]
    _remove_runtime_artifacts()


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    if os.environ.get(
        "BUSINESAIOS_SESSION_FINISH_CLEANUP",
        "",
    ).strip() == "1":
        _remove_runtime_artifacts()


def _item_requests_runtime_artifact_cleanup(item) -> bool:  # type: ignore[no-untyped-def]
    """Return True only for tests that explicitly request artifact cleanup."""

    if os.environ.get("BUSINESAIOS_PER_TEST_CLEANUP", "").strip() == "1":
        return True
    path = Path(str(item.fspath)).resolve()
    try:
        rel = path.relative_to(ROOT).as_posix()
    except ValueError:
        rel = path.as_posix()
    return (
        rel in _RELEASE_INTEGRITY_TESTS
        or item.get_closest_marker("runtime_artifacts") is not None
    )


def pytest_runtest_setup(item) -> None:  # type: ignore[no-untyped-def]
    if _item_requests_runtime_artifact_cleanup(item):
        _remove_runtime_artifacts()


def pytest_runtest_teardown(item, nextitem) -> None:  # type: ignore[no-untyped-def]
    if _item_requests_runtime_artifact_cleanup(item):
        _remove_runtime_artifacts()
