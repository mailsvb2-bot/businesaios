from __future__ import annotations

from types import SimpleNamespace

import pytest

from runtime.boot.boot_core_assembly import build_core_assembly
from runtime.boot.core_assembly_args import CoreAssemblyArgs


@pytest.mark.parametrize("explicit_only", [False, True])
def test_build_core_assembly_uses_canonical_runtime_infra_builder(monkeypatch, explicit_only):
    seen = {}

    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_survival_and_economics', lambda: (object(), object()))
    def _fake_decision_core(**kwargs):
        seen['core_explicit'] = kwargs['explicit_command_only']
        return object(), object()
    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_decision_core', _fake_decision_core)
    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_guard', lambda **kwargs: object())
    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_reward_and_learning_components', lambda **kwargs: (object(), object(), object()))

    def _fake_build_runtime_infra(**kwargs):
        seen['kwargs'] = kwargs
        return object()

    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_runtime_infra', _fake_build_runtime_infra)
    def _fake_executor(**kwargs):
        seen['executor_explicit'] = kwargs['explicit_command_only']
        return kwargs['runtime_infra']
    monkeypatch.setattr('runtime.boot.boot_core_assembly.build_executor', _fake_executor)
    monkeypatch.setattr('runtime.boot.boot_core_assembly.bind_live_canary_executor', lambda *_: seen.update(canary=True))

    runtime_infra = SimpleNamespace(
        ledger=object(),
        snapshot_store=object(),
        outbox=object(),
        payment_outbox=object(),
        settings_gateway=object(),
        messaging_policy_event_store=object(),
        messaging_policy_read_service=object(),
        telegram_outbound_queue=object(),
    )
    args = CoreAssemblyArgs(
        policy_selector=object(),
        keyring=object(),
        schemas=object(),
        event_log=object(),
        decision_archive=object(),
        issuer_id='issuer',
        runtime_infra=runtime_infra,
        handlers=object(),
        policy_registry=object(),
        model_registry=object(),
        delivery_state=object(),
        explicit_command_only=explicit_only,
    )

    asm = build_core_assembly(args=args)
    assert asm.executor is not None
    assert seen['core_explicit'] is seen['executor_explicit'] is explicit_only
    assert seen.get('canary', False) is not explicit_only
    assert seen['kwargs']['delivery_state'] is args.delivery_state
    assert seen['kwargs']['telegram_outbound_queue'] is runtime_infra.telegram_outbound_queue
