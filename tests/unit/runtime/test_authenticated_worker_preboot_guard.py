"""Invalid envelope never loads or dispatches the canonical one-shot runtime."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from application.decisioning.authenticated_command import AuthenticatedDecisionCommandBinding
from core.security.keyring import Keyring
from entrypoints.api.request_context import RequestContext
from kernel.decision_crypto import decision_envelope_recovery_snapshot


@pytest.mark.parametrize("kind", ["malformed", "bad_schema", "expired", "not_yet_valid", "cross_tenant", "bad_signature", "tampered_payload"])
def test_worker_rejects_before_canonical_boot(kind):
    now = int(time.time() * 1000)
    issued = now - 120_000 if kind == "expired" else now + 120_000 if kind == "not_yet_valid" else now
    keyring = Keyring({"k1": {"secret": b"isolated-worker-guard-test", "revoked": False}}, "k1")
    binding = AuthenticatedDecisionCommandBinding(keyring=keyring, clock_ms=lambda: issued, ttl_ms=60_000)
    context = RequestContext(tenant_id="tenant-a", actor_id="actor-a", subject="actor-a",
                             metadata={"authenticated_principal": True})
    envelope = binding.signed_envelope(
        action="set_user_setting@v1", payload={"user_id": "actor-a", "key": "timezone", "value": "Europe/Moscow"},
        request_context=context, action_id="invalid-worker-envelope",
    )
    snapshot = decision_envelope_recovery_snapshot(envelope)
    if kind == "bad_schema":
        snapshot["schema_version"] = -1
    elif kind == "bad_signature":
        signature = snapshot["signature"]
        snapshot["signature"] = ("A" if signature[0] != "A" else "B") + signature[1:]
    elif kind == "tampered_payload":
        snapshot["decision"]["payload"] = {**snapshot["decision"]["payload"], "value": "UTC"}
    wire = "not-json" if kind == "malformed" else json.dumps(snapshot)
    # No production environment, credentials, data roots or actual provider calls inherited.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TMP", "TEMP", "TMPDIR", "LD_LIBRARY_PATH"}}
    env.update({"TENANT_ID": "tenant-b" if kind == "cross_tenant" else "tenant-a",
                "APP_ENV": "dev", "ENV": "dev", "STORAGE_BACKEND": "sqlite",
                "DECISION_SIGNING_KID": "k1", "DECISION_SIGNING_SECRET": "isolated-worker-guard-test"})
    child = """
import sys
from bootstrap.authenticated_runtime_worker import main
for name in ("bootstrap.system_builder", "runtime.business_autonomy.ontology_runtime",
             "boot.runtime_service_contracts", "application.decisioning.authenticated_command"):
    assert name not in sys.modules, (name, "loaded before signature validation")
try:
    main()
except (RuntimeError, ValueError, TypeError):
    for name in ("bootstrap.system_builder", "runtime.business_autonomy.ontology_runtime",
                 "boot.runtime_service_contracts", "application.decisioning.authenticated_command"):
        assert name not in sys.modules, (name, "loaded during invalid envelope rejection")
    print("AUTHENTICATED_WORKER_REJECTED_BEFORE_BOOT")
else:
    raise AssertionError("invalid or unauthorized envelope accepted")
"""
    result = subprocess.run([sys.executable, "-B", "-c", child], cwd=Path(__file__).resolve().parents[3],
                            input=wire, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "AUTHENTICATED_WORKER_REJECTED_BEFORE_BOOT"
