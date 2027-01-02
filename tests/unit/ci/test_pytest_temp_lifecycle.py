"""Heretofore leaked per-process temp directories are owned by the test run."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_CHILD = """
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from hypothesis import settings

data = Path(os.environ["DATA_DIR"])
hypothesis_db = Path(settings.default.database.path)
assert data.is_dir() and hypothesis_db.is_dir()
wrapper = Path(shutil.which("python")).parent
assert wrapper.name.startswith("bai-pytest-bin-")
assert Path(subprocess.check_output(["python", "-c", "import sys; print(sys.executable)"], text=True).strip()).resolve() == Path(sys.executable).resolve()
Path(os.environ["BAI_TEMP_PROOF"]).write_text(json.dumps({
    "data": str(data), "hypothesis": str(hypothesis_db), "wrapper": str(wrapper)
}))
if os.environ["BAI_TEMP_MODE"] == "collection_error":
    raise RuntimeError("intentional collection failure for temp-owner proof")
def test_child(tmp_path):
    proof = Path(os.environ["BAI_TEMP_PROOF"])
    payload = json.loads(proof.read_text())
    payload["pytest"] = str(tmp_path)
    proof.write_text(json.dumps(payload))
    if os.environ["BAI_TEMP_MODE"] == "replaced":
        data.rename(data.with_name(data.name + "-original"))
        data.mkdir()
        (data / "caller-owned").write_text("replacement")
    if os.environ["BAI_TEMP_MODE"] == "held_sqlite":
        import sqlite3
        global retained_connections
        retained_connections = [sqlite3.connect(root / "idempotency_records.sqlite3") for root in (data, tmp_path)]
        for connection in retained_connections:
            connection.execute("CREATE TABLE retained (id INTEGER)")
            connection.commit()
    assert os.environ["BAI_TEMP_MODE"] != "failed"
"""


def _child(tmp_path, *, mode, shared_tmp, runner_temp=None, external_data=None):
    project = tmp_path / "project"
    tests = project / "tests"
    tests.mkdir(parents=True)
    shutil.copyfile(ROOT / "tests" / "conftest.py", tests / "conftest.py")
    (tests / "test_child.py").write_text(_CHILD, encoding="utf-8")
    marker = tmp_path / "child.json"
    env = os.environ.copy()
    for key in ("DATA_DIR", "GITHUB_ACTIONS", "RUNNER_TEMP", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    env.update(TMPDIR=str(shared_tmp), PYTHONPATH=str(ROOT),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", BAI_TEMP_PROOF=str(marker),
               BAI_TEMP_MODE=mode, BUSINESAIOS_PYTEST_BIN_DIR=str(tmp_path / "wrappers"))
    if runner_temp is not None:
        env.update(GITHUB_ACTIONS="true", RUNNER_TEMP=str(runner_temp))
        env.pop("BUSINESAIOS_PYTEST_BIN_DIR")
    if external_data is not None:
        env["DATA_DIR"] = str(external_data)
    args = [sys.executable, "-m", "pytest", "-q", "tests/test_child.py"]
    if mode == "collect":
        args.append("--collect-only")
    return args, project, env, marker


def _read_finished(proc, marker, expected_exit):
    assert proc.returncode == expected_exit, proc.stdout + proc.stderr
    return json.loads(marker.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("mode", "expected_exit"), [("collect", 0), ("success", 0), ("failed", 1), ("collection_error", 2)])
def test_process_owned_temp_paths_removed_after_pytest(tmp_path, mode, expected_exit):
    pytest.importorskip("hypothesis")
    shared = tmp_path / "tmp"
    shared.mkdir()
    args, cwd, env, marker = _child(tmp_path, mode=mode, shared_tmp=shared)
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    observed = _read_finished(result, marker, expected_exit)
    for name in ("data", "hypothesis"):
        assert Path(observed[name]).parent == shared
        assert not Path(observed[name]).exists(), "process-owned directory leaked"
    assert not list(shared.glob("bai-test-data-*"))
    assert not list(shared.glob("bai-hypothesis-*"))
    assert Path(observed["wrapper"]).parent == tmp_path / "wrappers"
    assert not Path(observed["wrapper"]).exists()


def test_caller_supplied_data_is_never_allocated_or_removed(tmp_path):
    pytest.importorskip("hypothesis")
    shared = tmp_path / "tmp"
    shared.mkdir()
    provided = tmp_path / "provided"
    provided.mkdir()
    (provided / "sentinel").write_text("caller-owned", encoding="utf-8")
    args, cwd, env, marker = _child(tmp_path, mode="collect", shared_tmp=shared, external_data=provided)
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    observed = _read_finished(result, marker, 0)
    assert Path(observed["data"]) == provided
    assert (provided / "sentinel").read_text(encoding="utf-8") == "caller-owned"
    assert not list(shared.glob("bai-test-data-*")), "setdefault eagerly allocated unused temp data"
    assert not Path(observed["hypothesis"]).exists()


def test_parallel_runner_temp_ownership_is_unique(tmp_path):
    pytest.importorskip("hypothesis")
    shared, runner = tmp_path / "tmp", tmp_path / "runner-temp"
    shared.mkdir()
    runner.mkdir()
    actors = [_child(tmp_path / name, mode="success", shared_tmp=shared, runner_temp=runner)
              for name in ("first", "second")]
    jobs = [subprocess.Popen(args, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for args, cwd, env, _ in actors]
    try:
        results = []
        for proc, (_, _, _, marker) in zip(jobs, actors, strict=True):
            stdout, stderr = proc.communicate(timeout=60)
            assert proc.returncode == 0, stdout + stderr
            results.append(json.loads(marker.read_text(encoding="utf-8")))
    finally:
        for proc in jobs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    observed = [Path(row[name]) for row in results for name in ("data", "hypothesis", "wrapper")]
    assert len(set(observed)) == 6
    assert all(path.parent == runner and not path.exists() for path in observed)
    pytest_paths = [Path(row["pytest"]) for row in results]
    assert len(set(pytest_paths)) == 2
    assert all(path.is_relative_to(runner) and not path.exists() for path in pytest_paths)
    assert not list(runner.glob("bai-pytest-run-*"))
    for directory in (runner, shared):
        assert not list(directory.glob("bai-test-data-*"))
        assert not list(directory.glob("bai-hypothesis-*"))
        assert not list(directory.glob("bai-pytest-bin-*"))


def test_local_parallel_wrappers_share_only_caller_parent(tmp_path):
    pytest.importorskip("hypothesis")
    shared, parent = tmp_path / "tmp", tmp_path / "caller-wrappers"
    shared.mkdir()
    parent.mkdir()
    sentinel = parent / "python"
    sentinel.write_text("caller-owned wrapper", encoding="utf-8")
    actors = [_child(tmp_path / name, mode="success", shared_tmp=shared) for name in ("first", "second")]
    for _, _, env, _ in actors:
        env["BUSINESAIOS_PYTEST_BIN_DIR"] = str(parent)
    jobs = [subprocess.Popen(args, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for args, cwd, env, _ in actors]
    try:
        paths = []
        for proc, (_, _, _, marker) in zip(jobs, actors, strict=True):
            stdout, stderr = proc.communicate(timeout=60)
            assert proc.returncode == 0, stdout + stderr
            paths.append(Path(json.loads(marker.read_text(encoding="utf-8"))["wrapper"]))
    finally:
        for proc in jobs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    assert len(set(paths)) == 2
    assert all(path.parent == parent and not path.exists() for path in paths)
    assert sentinel.read_text(encoding="utf-8") == "caller-owned wrapper"
    assert list(parent.iterdir()) == [sentinel]


def test_local_default_wrapper_root_is_process_owned(tmp_path):
    pytest.importorskip("hypothesis")
    shared = tmp_path / "tmp"
    shared.mkdir()
    args, cwd, env, marker = _child(tmp_path, mode="success", shared_tmp=shared)
    env.pop("BUSINESAIOS_PYTEST_BIN_DIR")
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    observed = _read_finished(result, marker, 0)
    assert Path(observed["wrapper"]).parent == shared
    assert not list(shared.glob("bai-pytest-bin-*"))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork ownership")
def test_forked_child_cannot_remove_parent_temp_paths(tmp_path):
    pytest.importorskip("hypothesis")
    shared = tmp_path / "tmp"
    shared.mkdir()
    _, cwd, env, marker = _child(tmp_path, mode="collect", shared_tmp=shared)
    script = """
import json
import os
import runpy
import sys
from pathlib import Path
from hypothesis import settings

runpy.run_path("tests/conftest.py")
data = Path(os.environ["DATA_DIR"])
hypothesis_db = Path(settings.default.database.path)
pid = os.fork()
if pid == 0:
    sys.exit(0)
assert os.waitpid(pid, 0)[1] == 0
assert data.is_dir() and hypothesis_db.is_dir()
Path(os.environ["BAI_TEMP_PROOF"]).write_text(json.dumps({
    "data": str(data), "hypothesis": str(hypothesis_db)
}))
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    observed = _read_finished(result, marker, 0)
    assert all(not Path(observed[key]).exists() for key in ("data", "hypothesis"))

@pytest.mark.parametrize(("mode","expected_exit"), [("success",0),("failed",1)])
def test_runner_pytest_standard_tmp_path_is_process_owned(tmp_path, mode, expected_exit):
    pytest.importorskip("hypothesis")
    shared, runner = tmp_path / "tmp", tmp_path / "runner"
    shared.mkdir()
    runner.mkdir()
    unrelated = runner / "caller"
    unrelated.mkdir()
    marker_path = unrelated / "keep"
    marker_path.write_text("unchanged")
    args, cwd, env, marker = _child(tmp_path, mode=mode, shared_tmp=shared, runner_temp=runner)
    result = subprocess.run(args,cwd=cwd,env=env,text=True,capture_output=True,timeout=60)
    observed = _read_finished(result,marker,expected_exit)
    scratch = Path(observed["pytest"])
    assert scratch.is_relative_to(runner)
    assert scratch.parts[len(runner.parts)].startswith("bai-pytest-run-")
    assert not list(runner.glob("bai-pytest-run-*"))
    assert not list(shared.glob("pytest-of-*"))
    assert marker_path.read_text() == "unchanged"


def test_runner_explicit_basetemp_remains_caller_owned(tmp_path):
    pytest.importorskip("hypothesis")
    shared, runner = tmp_path / "tmp", tmp_path / "runner"
    shared.mkdir()
    runner.mkdir()
    args, cwd, env, marker = _child(tmp_path,mode="success",shared_tmp=shared,runner_temp=runner)
    explicit = tmp_path / "explicit"
    result = subprocess.run([*args,"--basetemp",str(explicit)],cwd=cwd,env=env,text=True,capture_output=True,timeout=60)
    observed = _read_finished(result,marker,0)
    assert Path(observed["pytest"]).is_relative_to(explicit)
    assert explicit.is_dir()
    assert not list(runner.glob("bai-pytest-run-*"))


def _run_hard_exit(args, cwd, env, monkeypatch, launcher):
    from scripts.ci import subprocess_io

    # The parent owns a private root, the child writes exact allocation identities.
    # Keep the real worker command but execute in the isolated fixture repository.
    fixture_env = env
    def isolated_command(command, *, timeout=None, env=None):
        return subprocess.run(command, cwd=cwd, env={**fixture_env, **(env or {})}, text=True, capture_output=True, timeout=timeout)

    monkeypatch.setattr(subprocess_io, "run_command", isolated_command)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", fixture_env["RUNNER_TEMP"])
    if launcher == "ci":
        return subprocess_io.run_pytest(args[1:], timeout=60)
    pytest.importorskip("coverage")
    result = subprocess_io.run_managed_pytest_command([sys.executable, "-m", "scripts.ci.coverage_pytest_runner", *args[3:]], timeout=60)
    assert any(p.stat().st_size > 0 for p in cwd.glob(".coverage.*")), "coverage must be saved before hard exit"
    return result


@pytest.mark.parametrize("launcher", ["ci", "coverage"])
@pytest.mark.parametrize(("mode", "expected_exit"), [("success", 0), ("failed", 1), ("collection_error", 2), ("replaced", 1), ("held_sqlite", 0)])
def test_hard_exit_runners_release_process_owned_scratch(tmp_path, monkeypatch, launcher, mode, expected_exit):
    pytest.importorskip("hypothesis")
    shared, runner = tmp_path / "tmp", tmp_path / "runner"
    shared.mkdir()
    runner.mkdir()
    sentinel = runner / "caller-owned"
    sentinel.mkdir()
    (sentinel / "keep").write_text("unchanged", encoding="utf-8")
    args, cwd, env, marker = _child(tmp_path, mode=mode, shared_tmp=shared, runner_temp=runner)
    result = _run_hard_exit(args, cwd, env, monkeypatch, launcher)
    observed = _read_finished(result, marker, expected_exit)
    for key in ("data", "hypothesis", "wrapper", "pytest"):
        if key in observed and not (key == "data" and mode == "replaced"):
            assert not Path(observed[key]).exists(), f"{launcher} leaked {key}"
    if mode == "replaced":
        changed = Path(observed["data"])
        assert (changed / "caller-owned").read_text(encoding="utf-8") == "replacement"
        assert "scratch identity changed" in result.stderr
        assert changed.parent.parent == runner and changed.parent.name.startswith("bai-pytest-owned-")
        assert sorted(p.name for p in changed.parent.iterdir()) == sorted(["owned.jsonl", changed.name, changed.name + "-original"])
        assert sorted(p.name for p in runner.iterdir()) == sorted(["caller-owned", changed.parent.name])
    else:
        assert sorted(p.name for p in runner.iterdir()) == ["caller-owned"]
    assert (sentinel / "keep").read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("launcher", ["ci", "coverage"])
def test_hard_exit_preserves_caller_data_and_basetemp(tmp_path, monkeypatch, launcher):
    pytest.importorskip("hypothesis")
    shared, runner, external_data = (tmp_path / name for name in ("tmp", "runner", "external-data"))
    for path in (shared, runner, external_data):
        path.mkdir()
    (external_data / "keep").write_text("caller-owned", encoding="utf-8")
    explicit = tmp_path / "explicit-basetemp"
    args, cwd, env, marker = _child(tmp_path, mode="success", shared_tmp=shared, runner_temp=runner, external_data=external_data)
    result = _run_hard_exit([*args, "--basetemp", str(explicit)], cwd, env, monkeypatch, launcher)
    observed = _read_finished(result, marker, 0)
    assert Path(observed["data"]) == external_data
    assert (external_data / "keep").read_text(encoding="utf-8") == "caller-owned"
    assert Path(observed["pytest"]).is_relative_to(explicit)
    assert explicit.is_dir()
    assert not list(runner.iterdir())
