"""Prove the explicit bootstrap's existing executor and signed effect stay equivalent."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def test_explicit_worker_entrypoint_preserves_canonical_boot_and_effect(tmp_path):
    from tests.api.test_authenticated_runtime_effect_journey import _clean_test_environment

    results = []
    for mode in ("old", "new"):
        root = tmp_path / mode
        root.mkdir()
        env = {**_clean_test_environment(root), "APP_ENV": "dev", "ENV": "dev", "RUN_MODE": "demo",
               "STORAGE_BACKEND": "sqlite", "DATA_DIR": str(root), "BUSINESAIOS_DATA_DIR": str(root),
               "BUSINESAIOS_HOME": str(root / "home"), "RUNTIME_DIR": str(root / "runtime"),
               "TENANT_ID": "stage33-parity", "BUSINESAIOS_ALLOW_NETWORK": "0",
               "BUSINESAIOS_KEY_PROVIDER_MASTER_KEY_PATH": str(root / "master.key"),
               "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
        completed = subprocess.run([sys.executable, "-B", __file__, mode], env=env,
                                   capture_output=True, text=True, timeout=100)
        assert completed.returncode == 0, completed.stdout + completed.stderr
        [line] = [line for line in completed.stdout.splitlines() if line.startswith("STAGE33_PARITY ")]
        results.append(json.loads(line.removeprefix("STAGE33_PARITY ")))
    old, new = results
    assert old.pop("telegram_transport_imported") is True
    assert new.pop("telegram_transport_imported") is False
    assert old == new


def _run(mode):
    import main
    from application.decisioning.authenticated_command import (
        AuthenticatedDecisionCommandBinding,
        authorize_authenticated_command,
    )
    from boot.runtime_service_contracts import execute_authenticated_runtime_action
    from bootstrap.boot_phases import boot_phase_20_keyring
    from core.users.read_model import user_settings
    from entrypoints.api.request_context import RequestContext
    from kernel.world_state import WorldStateV1
    from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store

    tenant, actor = "stage33-parity", "actor"
    store, store_stack = build_canonical_ontology_event_store(None)
    try:
        # Force the old delegation only in the comparison child. The actual
        # main.py frame and sole canonical builder remain present in both modes.
        if mode == "old":
            original_import = main.import_module
            main.import_module = lambda name: original_import("runtime.entrypoints.telegram_longpoll" if name == "runtime.boot.system_builder" else name)
        core, executor, log, execution_store, payment_outbox, stack, learning_job = main.build_system(
            event_store=store, explicit_command_only=True)
        try:
            assert execution_store is store
            assert executor._runtime_infra.event_store is store
            assert executor._events is log and log.tenant_id == tenant
            assert executor._decision_core is core and learning_job is None
            assert executor._runtime_infra.telegram_outbound_queue is None
            assert executor._runtime_infra.payment_outbox is payment_outbox
            assert executor._archive is executor._runtime_infra.decision_archive
            assert executor._snapshot_store is executor._runtime_infra.snapshot_store
            assert executor.api_security_owner_bundle is executor._effects.api_security_owner_bundle
            assert executor.web_bundle is executor._effects.web_bundle
            for key in ("ledger", "snapshot_store", "decision_archive", "outbox", "payment_outbox",
                        "settings_gateway", "messaging_policy_event_store", "messaging_policy_read_service",
                        "tenant_registry", "tenant_policy_store", "tenant_quota_guard", "tenant_runtime_isolation",
                        "tenant_execution_budget_guard", "tenant_runtime_lease_store", "tenant_admission_backend",
                        "tenant_runtime_reconciler", "tenant_runtime_fencing_registry", "tenant_metrics_store",
                        "tenant_migration_lock_backend"):
                assert getattr(executor._runtime_infra, key) is not None, key
            def world(context, body):
                return WorldStateV1(schema_version=1, user={"id": actor, "settings": user_settings(store, tenant_id=tenant, user_id=actor)},
                                    session={"source": "authenticated_api"}, product={}, economy={},
                                    timestamp_ms=int(time.time()*1000), tenant_id=tenant, user_id=actor,
                                    meta={"business_id": body.get("business_id", "")})
            binding = AuthenticatedDecisionCommandBinding(keyring=boot_phase_20_keyring("dev"),
                world_state_provider=world, snapshot_store=executor._snapshot_store)
            context = RequestContext(tenant_id=tenant, actor_id=actor, subject=actor,
                request_id="stage33-request", correlation_id="stage33-correlation",
                metadata={"authenticated_principal": True, "principal_roles": ("system",)})
            envelope = binding.signed_envelope(action="set_user_setting@v1",
                payload={"user_id": actor, "key": "timezone", "value": "Europe/Moscow", "idempotency_key": "stage33-setting"},
                request_context=context, action_id="stage33-setting")
            authority = lambda decision: authorize_authenticated_command(decision, event_store=store)
            result = execute_authenticated_runtime_action(envelope, executor=executor, authority=authority)
            assert result["status"] == "verified", result
            assert user_settings(store, tenant_id=tenant, user_id=actor) == {"timezone": "Europe/Moscow"}
            events = list(store.iter_events(tenant_id=tenant, event_type="user_setting_set", start_ms=0))
            assert len(events) == 1
            archived = executor._archive.get(envelope.decision.decision_id)
            assert archived.decision.action == envelope.decision.action
            assert archived.signature == envelope.signature
            details = result["details"]
            assert details["decision_id"] == envelope.decision.decision_id
            assert details["correlation_id"] == envelope.decision.correlation_id
            print("STAGE33_PARITY " + json.dumps({
                "telegram_transport_imported": "runtime.entrypoints.telegram_longpoll" in sys.modules,
                "handlers": sorted(executor._handlers.actions()),
                "policy": executor._policy_registry.active_ref().policy_id,
                "decision": details["decision_id"], "correlation": details["correlation_id"],
                "effect_status": result["status"], "effect_event_count": len(events),
                "setting": user_settings(store, tenant_id=tenant, user_id=actor),
                "core_type": type(core).__qualname__, "executor_type": type(executor).__qualname__,
            }, sort_keys=True))
        finally:
            stack.close()
    finally:
        store_stack.close()


if __name__ == "__main__":
    _run(sys.argv[1])
