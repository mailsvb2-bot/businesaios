"""The CI smoke owns only its automatically allocated per-process scratch."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_CHILD = """
import json, os, sys
from pathlib import Path
from scripts.ci.step_boot_smoke import _prepare_boot_smoke_env
_prepare_boot_smoke_env()
data = Path(os.environ['DATA_DIR'])
runtime = Path(os.environ['RUNTIME_DIR'])
for directory in (data, runtime):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'synthetic-smoke.txt').write_text('proof')
Path(os.environ['MARKER']).write_text(json.dumps({'data': str(data), 'runtime': str(runtime)}))
if os.environ.get('FORK') == '1':
    child = os.fork()
    if child == 0:
        sys.exit(0)
    assert os.waitpid(child, 0)[1] == 0
    assert data.is_dir() and runtime.is_dir()
sys.exit(int(os.environ.get('EXIT_STATUS', '0')))
"""


def _environment(base: Path, runner: Path, shared: Path, **overrides):
    env = dict(os.environ)
    for key in ('DATA_DIR', 'RUNTIME_DIR', 'BAIOS_BOOT_SMOKE_ROOT', 'RUNNER_TEMP', 'GITHUB_ACTIONS', 'FORK', 'EXIT_STATUS'):
        env.pop(key, None)
    env.update(PYTHONPATH=str(ROOT), GITHUB_ACTIONS='true', GITHUB_RUN_ID='synthetic-ci-boot',
               GITHUB_RUN_ATTEMPT='1', GITHUB_JOB='business-critical', RUNNER_TEMP=str(runner), TMPDIR=str(shared),
               MARKER=str(base / 'boot-paths.json'), **{key: str(value) for key, value in overrides.items()})
    return env


def _paths(env):
    return {key: Path(value) for key, value in json.loads(Path(env['MARKER']).read_text()).items()}


def _run(env, expected=0):
    result = subprocess.run([sys.executable, '-c', _CHILD], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == expected, result.stdout + result.stderr
    return _paths(env)


@pytest.mark.parametrize('status', [0, 1])
def test_boot_scratch_is_runner_local_and_removed_after_exit(tmp_path, status):
    runner, shared = tmp_path / 'runner', tmp_path / 'tmp'
    runner.mkdir()
    shared.mkdir()
    paths = _run(_environment(tmp_path, runner, shared, EXIT_STATUS=status), expected=status)
    scratch = paths['data'].parents[1]
    assert scratch.parent == runner and scratch.name.startswith('businesaios-boot-smoke-')
    assert paths['runtime'].parent == scratch
    assert not scratch.exists()
    assert list(runner.iterdir()) == list(shared.iterdir()) == []


def test_parallel_boot_processes_have_distinct_owned_roots(tmp_path):
    runner, shared = tmp_path / 'runner', tmp_path / 'tmp'
    runner.mkdir()
    shared.mkdir()
    bases = [tmp_path / 'a', tmp_path / 'b']
    for base in bases:
        base.mkdir()
    envs = [_environment(base, runner, shared) for base in bases]
    jobs = [subprocess.Popen([sys.executable, '-c', _CHILD], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for env in envs]
    try:
        roots = []
        for proc, env in zip(jobs, envs, strict=True):
            stdout, stderr = proc.communicate(timeout=60)
            assert proc.returncode == 0, stdout + stderr
            roots.append(_paths(env)['runtime'].parent)
    finally:
        for proc in jobs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    assert len(set(roots)) == 2
    assert all(root.parent == runner and not root.exists() for root in roots)
    assert list(runner.iterdir()) == list(shared.iterdir()) == []


def test_caller_owned_boot_root_and_data_paths_preserved(tmp_path):
    runner, shared, root = (tmp_path / name for name in ('runner', 'tmp', 'caller-root'))
    for directory in (runner, shared, root):
        directory.mkdir()
    sentinel = root / 'sentinel'
    sentinel.write_text('caller-owned')
    paths = _run(_environment(tmp_path, runner, shared, BAIOS_BOOT_SMOKE_ROOT=root), expected=0)
    assert paths['runtime'] == root / 'runtime'
    assert paths['data'] == root / 'data' / 'ci-demo-tenant'
    assert sentinel.read_text() == 'caller-owned'
    provided_data, provided_runtime = root / 'custom-data', root / 'custom-runtime'
    paths = _run(_environment(tmp_path, runner, shared, DATA_DIR=provided_data, RUNTIME_DIR=provided_runtime), expected=0)
    assert paths == {'data': provided_data, 'runtime': provided_runtime}
    assert all((path / 'synthetic-smoke.txt').is_file() for path in paths.values())
    assert list(runner.iterdir()) == list(shared.iterdir()) == []


def test_no_runner_falls_back_to_private_temp(tmp_path):
    shared = tmp_path / 'tmp'
    shared.mkdir()
    paths = _run(_environment(tmp_path, tmp_path / 'missing-runner', shared))
    scratch = paths['runtime'].parent
    assert scratch.parent == shared and not scratch.exists()


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='POSIX fork ownership')
def test_forked_child_cannot_remove_parent_boot_root(tmp_path):
    runner, shared = tmp_path / 'runner', tmp_path / 'tmp'
    runner.mkdir()
    shared.mkdir()
    paths = _run(_environment(tmp_path, runner, shared, FORK=1))
    assert not paths['runtime'].parent.exists()
