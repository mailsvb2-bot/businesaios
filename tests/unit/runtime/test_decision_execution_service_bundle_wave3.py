from __future__ import annotations

from dataclasses import dataclass

from runtime.execution.decision_execution_service import (
    build_bound_decision_execution_service,
    build_bound_decision_execution_service_spec,
    validate_and_run_decision_command,
)


@dataclass
class _Decision:
    decision_id: str
    correlation_id: str


@dataclass
class _Envelope:
    decision: _Decision
    keyring: str
    validated: int


class _Executor:
    def __init__(self) -> None:
        self.envelopes = []

    def execute(self, envelope):
        self.envelopes.append(envelope)
        return {'status': 'ok', 'envelope': envelope}


class _Command:
    def __init__(self) -> None:
        self.validated = 0

    def validate(self):
        self.validated += 1

    def to_signed_envelope(self, keyring):
        return _Envelope(
            decision=_Decision(decision_id='d-1', correlation_id='c-1'),
            keyring=keyring,
            validated=self.validated,
        )


def test_build_bound_decision_execution_service_spec_is_lossless() -> None:
    executor = _Executor()
    spec = build_bound_decision_execution_service_spec(executor=executor, keyring='kr')
    assert spec.executor is executor
    assert spec.keyring == 'kr'


def test_validate_and_run_decision_command_uses_service_owner(monkeypatch) -> None:
    executor = _Executor()
    service = build_bound_decision_execution_service(executor=executor, keyring='kr')
    command = _Command()

    monkeypatch.setattr('importlib.import_module', lambda _: type('M', (), {'DecisionCommand': _Command}))
    result = validate_and_run_decision_command(service=service, command=command)

    assert result['status'] == 'ok'
    assert executor.envelopes[0].keyring == 'kr'
    assert executor.envelopes[0].validated == 1


def test_authenticated_worker_transport_is_fixed_and_never_retries(monkeypatch) -> None:
    import subprocess
    import sys
    from types import SimpleNamespace

    import runtime.execution.decision_execution_service as owner
    from runtime.effects import _effects_impl

    snapshot = {"signed": "test"}
    monkeypatch.setattr(owner, "decision_envelope_recovery_snapshot", lambda _: snapshot)
    monkeypatch.setenv("TENANT_ID", "parent")
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, args, output='{"status":"verified"}')
        return SimpleNamespace(returncode=0, stdout="[]")

    monkeypatch.setattr(_effects_impl().subprocess, "run", run)
    for count in (1, 2, 3):
        assert owner.execute_authenticated_tenant_worker(tenant_id="isolated", envelope=object()) is None
        assert len(calls) == count
        args, kwargs = calls[-1]
        assert args == [sys.executable, "-m", "bootstrap.authenticated_runtime_worker"]
        assert kwargs["env"]["TENANT_ID"] == "isolated"
        assert _effects_impl().os.environ["TENANT_ID"] == "parent"
        assert kwargs["input"] == '{"signed": "test"}' and kwargs["timeout"] == 30 and kwargs["check"] is True
