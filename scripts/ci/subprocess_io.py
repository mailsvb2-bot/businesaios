from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from scripts.ci.paths import repo_root

DEFAULT_TIMEOUT_SECONDS = float(os.environ.get("CI_STEP_TIMEOUT_SECONDS", "90"))
PYTEST_REQUIRED_PLUGINS = ("pytest_asyncio.plugin",)

PRESERVED_ENV_KEYS = (
    "PATH",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "LANG",
    "LC_ALL",
    "TZ",
    "TMPDIR",
    "LD_LIBRARY_PATH", "SYSTEMROOT", "INCLUDE", "LIB", "LIBPATH",
    "CARGO_NET_OFFLINE", "GITHUB_ACTIONS",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_JOB",
    "RUNNER_TEMP",
    "BAIOS_BOOT_SMOKE_ROOT",
    "BUSINESAIOS_PYTEST_BIN_DIR",
)


@dataclass(frozen=True)
class CommandOutcome:
    returncode: int
    stdout: str
    stderr: str


def _base_env() -> dict[str, str]:
    # Keep CI subprocesses hermetic. The execution environment can contain
    # platform-specific CUA_DD/Jupyter variables that make pytest children hang
    # at shutdown; do not leak them into project gates. Dynamic linker paths and
    # a narrowly-scoped GitHub runner context are intentionally preserved so
    # self-hosted jobs can use runner-local Python builds and job-scoped temp
    # directories without falling back to shared /tmp paths.
    env: dict[str, str] = {}
    for key in PRESERVED_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["DD_TRACE_ENABLED"] = "0"
    env["DD_TRACE_STARTUP_LOGS"] = "0"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONPATH"] = str(repo_root())
    return env


def _merged_env(env: Mapping[str, str] | None = None, *, use_base_env: bool = True) -> dict[str, str]:
    merged_env = _base_env() if use_base_env else dict(os.environ)
    if env:
        merged_env.update({str(k): str(v) for k, v in env.items()})
    return merged_env




@contextmanager
def isolated_cargo_target(scope: str) -> Iterator[dict[str, str]]:
    """Keep Cargo build products outside the tracked repository tree."""

    normalized_scope = "".join(
        character if character.isalnum() or character in {"-", "_"} else "-"
        for character in str(scope).strip()
    ).strip("-") or "cargo"
    parent = Path(
        os.environ.get("BAIOS_CI_CARGO_TARGET_ROOT")
        or os.environ.get("RUNNER_TEMP")
        or tempfile.gettempdir()
    )
    parent.mkdir(parents=True, exist_ok=True)
    target_dir = Path(
        tempfile.mkdtemp(prefix=f"businesaios-{normalized_scope}-", dir=str(parent))
    )
    try:
        yield {"CARGO_TARGET_DIR": str(target_dir)}
    finally:
        shutil.rmtree(target_dir, ignore_errors=True)


def run_command(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    echo_output: bool = True,
    stream_output: bool = False,
) -> CommandOutcome:
    printable = " ".join(shlex.quote(part) for part in command)
    effective_timeout = DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout
    print(f"[ci] run {printable} (timeout={effective_timeout}s)", flush=True)
    if stream_output:
        # Playwright's progress must remain visible while it is running.
        # Run the entire webServer/browser process tree in its own session:
        # killing only npm on timeout can leave API/Vite on bound ports.
        process = subprocess.Popen(
            list(command), cwd=str(cwd or repo_root()),
            env=_merged_env(env), start_new_session=(os.name == "posix"),
        )
        try:
            returncode = process.wait(timeout=effective_timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                if os.name != "posix":
                    process.kill()
            # The leader may have exited while nested browser/web-server
            # children remain. Reap the entire isolated session either way.
            if os.name == "posix":
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            message = f"TIMEOUT after {effective_timeout}s: {printable}; browser child process group terminated"
            print(message, file=sys.stderr, flush=True)
            return CommandOutcome(returncode=124, stdout="", stderr=message)
        return CommandOutcome(returncode=returncode, stdout="", stderr="")
    try:
        completed = subprocess.run(
            list(command),
            cwd=str(cwd or repo_root()),
            env=_merged_env(env),
            text=True,
            capture_output=True,
            check=False,
            timeout=effective_timeout,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        message = f"TIMEOUT after {effective_timeout}s: {printable}\n{stderr}"
        print(message, file=sys.stderr)
        return CommandOutcome(returncode=124, stdout=stdout, stderr=message)
    if echo_output and completed.stdout:
        print(completed.stdout, end="")
    if echo_output and completed.stderr:
        print(completed.stderr, end="", file=sys.stderr)
    return CommandOutcome(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def stream_command(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    on_stdout_line: Callable[[str], None] | None = None,
    use_base_env: bool = True,
) -> int:
    process = subprocess.Popen(
        list(command),
        cwd=str(cwd or repo_root()),
        env=_merged_env(env, use_base_env=use_base_env),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
    )
    assert process.stdout is not None
    for line in process.stdout:
        if on_stdout_line is not None:
            on_stdout_line(line)
        else:
            print(line, end="")
    return int(process.wait())


def run_exact_checked(command: Sequence[str], *, env: Mapping[str, str], timeout: float,
                      cwd: Path | None = None, stdout=None):
    """Run an isolated release proof without inheriting ambient credentials or paths."""
    return subprocess.run(list(command), env=dict(env), cwd=cwd, timeout=timeout, check=True,
                          **({"stdout": stdout} if stdout is not None else {"capture_output": True, "text": True}))


def run_python(args: Sequence[str], *, timeout: float | None = None) -> CommandOutcome:
    # -S prevents implicit sitecustomize/usercustomize boot during non-test CI subprocesses.
    return run_command([sys.executable, "-S", *args], timeout=timeout)


def _pytest_args_with_required_plugins(args: Sequence[str]) -> list[str]:
    output = list(args)
    existing_plugins = {
        output[index + 1]
        for index, item in enumerate(output[:-1])
        if item == "-p"
    }
    insertion_index = 2 if len(output) >= 2 and output[0] == "-m" and output[1] == "pytest" else 0
    plugin_args: list[str] = []
    for plugin in PYTEST_REQUIRED_PLUGINS:
        if plugin not in existing_plugins:
            plugin_args.extend(["-p", plugin])
    return [*output[:insertion_index], *plugin_args, *output[insertion_index:]]


_owned_pytest_cleanups: list[Callable[[], None]] = []


def register_owned_pytest_scratch(cleanup: Callable[[], None]) -> None:
    _owned_pytest_cleanups.append(cleanup)


def exit_pytest_process(code: int) -> NoReturn:
    # This boundary never returns to an enclosing pytest process. Only these
    # explicitly owned resources run; unrelated interpreter exit hooks do not.
    for cleanup in reversed(_owned_pytest_cleanups):
        try:
            cleanup()
        except OSError as exc:
            print(f"pytest scratch cleanup failed: {exc}", file=sys.stderr, flush=True)
            code = code or 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def run_managed_pytest_command(command: Sequence[str], *, timeout: float | None = None, env: Mapping[str, str] | None = None) -> CommandOutcome:
    from scripts.ci.pytest_scratch import PID_ENV, ROOT_ENV, cleanup_parent_root, create_parent_root

    root, identity = create_parent_root()
    try:
        outcome = run_command(command, timeout=timeout, env={**(env or {}), ROOT_ENV: str(root), PID_ENV: ""})
    except BaseException:
        try:
            cleanup_parent_root(root, identity)
        except OSError as cleanup_error:
            print(f"pytest scratch cleanup failed: {cleanup_error}", file=sys.stderr, flush=True)
        raise
    try:
        cleanup_parent_root(root, identity)
    except OSError as exc:
        message = f"pytest scratch cleanup failed: {exc}"
        print(message, file=sys.stderr, flush=True)
        return CommandOutcome(outcome.returncode or 1, outcome.stdout, outcome.stderr + "\n" + message)
    return outcome


def run_pytest(args: Sequence[str], *, timeout: float | None = None) -> CommandOutcome:
    # pytest lives in site-packages; -S hides it. Keep user-site/plugin autoload
    # disabled, but explicitly load project-required plugin entrypoints. This
    # prevents async tests from being silently skipped while still blocking
    # ambient plugins.
    args_with_plugins = _pytest_args_with_required_plugins(args)
    command: list[str]
    if len(args_with_plugins) >= 2 and args_with_plugins[0] == "-m" and args_with_plugins[1] == "pytest":
        wrapper = (
            "import sys; from scripts.ci.pytest_scratch import begin_worker; begin_worker(); "
            "import pytest; from scripts.ci.subprocess_io import exit_pytest_process; "
            "exit_pytest_process(int(pytest.main(sys.argv[1:])))"
        )
        command = [sys.executable, "-c", wrapper, *args_with_plugins[2:]]
    else:
        command = [sys.executable, *args_with_plugins]
    return run_managed_pytest_command(command, timeout=timeout)


__all__ = [
    "CommandOutcome",
    "isolated_cargo_target",
    "run_command",
    "run_python",
    "run_pytest",
    "stream_command",
]
