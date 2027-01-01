"""Execute actual workflow shell steps with two overlapping synthetic jobs."""
import os
import subprocess
from pathlib import Path

import yaml


def _step(workflow: str, job: str, name: str) -> str:
    doc = yaml.safe_load(Path(f".github/workflows/{workflow}.yml").read_text())
    return next(s["run"] for s in doc["jobs"][job]["steps"] if s.get("name") == name)


def _environment(root: Path, run: str, job: str, attempt: str = "1") -> dict[str, str]:
    return {
        **os.environ,
        "RUNNER_TEMP": str(root),
        "GITHUB_RUN_ID": run,
        "GITHUB_RUN_ATTEMPT": attempt,
        "GITHUB_JOB": job,
        "GITHUB_ENV": str(root / f"{run}-{attempt}-{job}.env"),
    }


def _run(script: str, cwd: Path, env: dict[str, str], *, check: bool = True):
    return subprocess.run(
        ["bash", "-c", script], cwd=cwd, env=env, check=check,
        capture_output=True, text=True, timeout=30,
    )


def test_clean_archive_is_owned_by_each_job_and_attempt(tmp_path: Path) -> None:
    build = _step("ci", "clean-source", "Build exact tracked source archive")
    verify = _step("ci", "clean-source", "Verify archive without git metadata")
    assert "/tmp/businesaios-clean-source" not in build + verify
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Synthetic CI"], check=True)
    runner = tmp_path / "runner"
    runner.mkdir()
    unrelated = runner / "unrelated"
    unrelated.mkdir()
    paths = []
    environments = []
    for attempt in ("1", "2"):
        (repo / "marker").write_text(attempt)
        subprocess.run(["git", "-C", str(repo), "add", "marker"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", attempt], check=True)
        env = _environment(runner, "123", "clean-source", attempt)
        _run(build, repo, env)
        key, value = Path(env["GITHUB_ENV"]).read_text().strip().split("=", 1)
        env[key] = value
        environments.append(env)
        paths.append(Path(value))
    assert paths[0] != paths[1]
    assert [(p / "source/marker").read_text() for p in paths] == ["1", "2"]
    stub = tmp_path / "bin"
    stub.mkdir()
    python = stub / "python"
    python.write_text('#!/bin/bash\nset -eu\ntest -f marker\ntest ! -d .git\ntest -d "$TMPDIR"\nexit "${SYNTHETIC_STATUS:-0}"\n')
    python.chmod(0o700)
    for env in environments:
        env["PATH"] = str(stub) + os.pathsep + env["PATH"]
    # A cannot claim or clean B's archive, even with a wrong environment value.
    foreign = {**environments[0], "BAIOS_CLEAN_SOURCE_SCRATCH": str(paths[1])}
    assert _run(verify, repo, foreign, check=False).returncode == 2
    assert paths[1].is_dir()
    _run(verify, repo, environments[0])
    assert not paths[0].exists()
    assert (paths[1] / "source/marker").read_text() == "2"
    assert _run(verify, repo, {**environments[1], "SYNTHETIC_STATUS": "7"}, check=False).returncode == 7
    assert not paths[1].exists()
    assert unrelated.is_dir()


def test_full_gate_concurrent_jobs_get_independent_pytest_roots(tmp_path: Path) -> None:
    gate = _step("full-ci", "full-gate", "Run canonical full CI gate")
    reset = _step("full-ci", "full-gate", "Reset mutable tool caches before literal pytest")
    assert "/tmp/pytest-of-" not in reset
    runner = tmp_path / "runner"
    runner.mkdir()
    stub = tmp_path / "bin"
    stub.mkdir()
    python = stub / "python"
    python.write_text(
        '#!/bin/bash\nset -eu\n'
        'test -d "$TMPDIR"\n'
        'printf "%s" "$TMPDIR" > "$RUNNER_TEMP/$GITHUB_RUN_ID.ready"\n'
        'touch "$TMPDIR/own"\n'
        'for i in {1..100}; do test -f "$RUNNER_TEMP/$OTHER_RUN.ready" && break; sleep .05; done\n'
        'test -f "$RUNNER_TEMP/$OTHER_RUN.ready"\n'
        'test -f "$TMPDIR/own"\n'
    )
    python.chmod(0o700)
    processes = []
    for run, other in (("100", "200"), ("200", "100")):
        env = _environment(runner, run, "full-gate")
        env["PATH"] = str(stub) + os.pathsep + env["PATH"]
        env["OTHER_RUN"] = other
        processes.append(subprocess.Popen(["bash", "-c", gate], cwd=tmp_path, env=env))
    assert [p.wait(timeout=15) for p in processes] == [0, 0]
    paths = [Path((runner / f"{run}.ready").read_text()) for run in ("100", "200")]
    assert paths[0] != paths[1]
    assert all(p.parent == runner and not p.exists() for p in paths)
