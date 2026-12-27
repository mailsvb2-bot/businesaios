"""Process-isolated explicit API delivery; no new action or decision owner."""
from __future__ import annotations

import json
import os
import sys
import time
from contextlib import redirect_stdout

from bootstrap.boot_phases import boot_phase_20_keyring
from kernel.decision_crypto import (
    decision_envelope_from_recovery_snapshot,
    load_keyring_secret,
    verify_signed_material,
)
from runtime.wiring import resolve_storage_config


def main():
    envelope = decision_envelope_from_recovery_snapshot(json.load(sys.stdin))
    decision = envelope.decision
    keyring = boot_phase_20_keyring(resolve_storage_config().env)
    if (decision.payload.get("tenant_id") != os.environ.get("TENANT_ID")
            or not decision.issued_at_ms <= int(time.time()*1000) <= decision.expires_at_ms
            or not verify_signed_material(decision=decision, payload_hash_value=envelope.payload_hash,
                                          signature=envelope.signature, kid=envelope.kid,
                                          secret=load_keyring_secret(keyring=keyring, kid=envelope.kid))):
        raise RuntimeError("authenticated tenant dispatch rejected")
    with redirect_stdout(sys.stderr):
        from application.decisioning.authenticated_command import authorize_authenticated_command
        from boot.runtime_service_contracts import execute_authenticated_runtime_action
        from main import build_system
        from runtime.business_autonomy.ontology_runtime import build_canonical_ontology_event_store

        store, store_stack = build_canonical_ontology_event_store(None)
        try:
            _, executor, _, execution_store, _, stack, _ = build_system(event_store=store, explicit_command_only=True)
            try:
                if execution_store is not store:
                    raise RuntimeError("canonical tenant event store mismatch")
                result = execute_authenticated_runtime_action(envelope, executor=executor, authority=lambda candidate: authorize_authenticated_command(candidate, event_store=store))
            finally:
                stack.close()
        finally:
            store_stack.close()
    sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
